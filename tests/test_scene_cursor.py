"""The status bar's reading of the point under the pointer: beside its easting, northing and RL,
what is drawn there nearest the eye, by name: the ground as the terrain, which carries no image
(the owner's decision of 9 December 2026), and a shell's quantity and level; and the depth of the
point below the ground the view draws; in English and in Mongolian."""

from __future__ import annotations

import base64

import numpy as np

from mining_pipeline.products.scene_browser import render_scene_html
from mining_pipeline.products.scene_compose import cell_record
from tests.helpers.browser import before_first_draw, browser_result, require_browser
from tests.helpers.scenes import _scene


def _flat_terrain(cells: int = 13) -> dict:
    """Flat ground at RL 0 over 300 m by 300 m."""

    return {
        "nx": cells,
        "ny": cells,
        "extent": [-150, -150, 150, 150],
        "z": base64.b64encode(np.zeros(cells * cells, "<f4").tobytes()).decode(),
        "observed_valid": [True] * (cells * cells),
        "derived_interpolated": [False] * (cells * cells),
        "min": 0.0,
        "max": 0.0,
    }


def _slab(west: float, east: float) -> dict:
    """The 10 m cells of a slab from ``west`` to ``east`` and 100 m south to 100 m north, its top
    at RL -40, as a shell's record carries them."""

    steps = np.arange(5.0, 200.0, 10.0)
    centres = [
        (west + x, -100.0 + y, -45.0) for x in np.arange(5.0, east - west, 10.0) for y in steps
    ]
    return cell_record(centres, 10.0)


def _view() -> dict:
    scene = _scene()
    scene["terrain"] = _flat_terrain()
    # The shell lies under the ground, which hides it until the ground is set to None.
    body = {
        key: value for key, value in scene["bodies"][0].items() if key not in ("vertices", "faces")
    }
    scene["bodies"] = [{**body, "cell_mask": _slab(-100.0, 100.0)}]
    scene["drillholes"] = []
    return scene


CHECKS = r"""
window.addEventListener('load',()=>setTimeout(async()=>{
 const result={};
 const sleep=ms=>new Promise(resolve=>setTimeout(resolve,ms));
 const ready=async test=>{for(let k=0;k<100&&!test();k++)await sleep(30);};
 try{
  panels.show(null);camera.orient(0,0);draw();
  // The status bar's reading of the point under the pointer at (east, north) on the ground.
  const status=async(east,north)=>{draw();const at=project(east,north,0);cursorAt=[at.x,at.y];readCursor();
   await ready(()=>!/reading|уншиж/.test(document.querySelector('#coords .value')?.textContent||''));
   const value=document.querySelector('#coords .value');return value?value.textContent:null;};
  await ready(()=>three?.pending()===0);
  // The ground, drawn as grey relief, over the shell and beyond it; with the ground not drawn,
  // the shell beneath.
  result.relief=[await status(0,0),await status(125,125)];
  result.cursor=document.querySelector('#coords .here').textContent;
  groundOpacity=0;draw();result.shell=await status(0,0);groundOpacity=1;
  // Over nothing the bar says nothing more than the point.
  cursorAt=[2,innerHeight-40];readCursor();result.empty=[document.querySelector('#coords .value'),document.querySelector('#coords .here'),document.getElementById('coords').textContent.includes('Cursor: —')];
  // In Mongolian.
  SceneI18n.set('mn');result.mongolian=[await status(125,125)];
  groundOpacity=0;draw();result.mongolian.push(await status(0,0));
 }catch(e){result.error=String(e&&e.stack||e);}
 const out=document.createElement('pre');out.id='cursor-result';out.textContent=JSON.stringify(result);document.body.append(out);
},300));
"""


def test_the_status_bar_reads_the_cell_under_the_pointer(tmp_path):
    browser = require_browser("the status bar's reading under the pointer")
    page = before_first_draw(render_scene_html(_view()), CHECKS)
    result = browser_result(
        browser, tmp_path, page, "cursor-result", window="1200,800", budget_ms=20000, timeout=120
    )
    assert "error" not in result, result["error"]
    assert result["relief"] == ["Terrain", "Terrain"]
    assert result["cursor"].startswith("Cursor: E ")
    assert result["shell"] == "Chargeability ≥ 12.5 mV/V"
    assert result["empty"] == [None, None, True]
    assert result["mongolian"][0] == "Газрын гадарга"
    assert (
        result["mongolian"][1].endswith("12.5 mV/V") and result["mongolian"][1] != result["shell"]
    )


DEPTHS = r"""
window.addEventListener('load',()=>setTimeout(async()=>{
 const result={};
 const sleep=ms=>new Promise(resolve=>setTimeout(resolve,ms));
 const ready=async test=>{for(let k=0;k<100&&!test();k++)await sleep(30);};
 try{
  panels.show(null);camera.orient(0,0);draw();await ready(()=>three?.pending()===0);
  // The point under the pointer at (east, north, height) and the depth the bar gives it.
  const depth=(east,north,height)=>{draw();const at=project(east,north,height);cursorAt=[at.x,at.y];readCursor();
   const span=document.querySelector('#coords .depth');return [cursor?Math.round(cursor[2]+O[2]):null,span?span.textContent:null];};
  // On the sloping ground: at the ground.
  result.ground=[depth(50,0,25),depth(-50,0,-25)];
  // The shell 40 m under RL 0, with the ground not drawn: below the ground the view draws there.
  groundOpacity=0;draw();result.shell=[depth(50,0,-40),depth(-50,0,-40)];groundOpacity=1;draw();
  // A surface standing over the ground: above it.
  geoVisible[0]=true;draw();result.above=depth(0,0,60);geoVisible[0]=false;
  // Beyond the terrain grid no depth is given.
  groundOpacity=0;draw();result.beyond=depth(140,0,-40);
  SceneI18n.set('mn');result.mongolian=depth(50,0,-40)[1];
 }catch(e){result.error=String(e&&e.stack||e);}
 const out=document.createElement('pre');out.id='depth-result';out.textContent=JSON.stringify(result);document.body.append(out);
},300));
"""


def _sloping_view() -> dict:
    """Ground rising 0.5 m a metre eastwards (RL 0 at easting 0) as far as 120 m east, a shell
    flat at RL -40 under it and a surface flat at RL 60 over it."""

    scene = _view()
    cells = 13
    east = np.linspace(-150, 120, cells)
    scene["terrain"] = {
        **_flat_terrain(cells),
        "extent": [-150, -150, 120, 150],
        "z": base64.b64encode(np.tile(0.5 * east, cells).astype("<f4").tobytes()).decode(),
        "min": float(0.5 * east.min()),
        "max": float(0.5 * east.max()),
    }
    scene["bodies"][0]["cell_mask"] = _slab(-150.0, 150.0)
    scene["geology"][0]["vertices"] = base64.b64encode(
        np.array([[-30, -30, 60], [30, -30, 60], [30, 30, 60], [-30, 30, 60]], "<f4").tobytes()
    ).decode()
    return scene


def test_the_status_bar_gives_the_depth_below_the_ground_at_the_pointer(tmp_path):
    browser = require_browser("the depth below the ground at the pointer")
    page = before_first_draw(render_scene_html(_sloping_view()), DEPTHS)
    result = browser_result(
        browser, tmp_path, page, "depth-result", window="1200,800", budget_ms=20000, timeout=120
    )
    assert "error" not in result, result["error"]
    assert result["ground"] == [[25, "at the ground"], [-25, "at the ground"]]
    assert result["shell"] == [[-40, "65 m below ground"], [-40, "15 m below ground"]]
    assert result["above"] == [60, "60 m above ground"]
    assert result["beyond"] == [-40, None]
    assert result["mongolian"] == "газраас 65 m доош"
