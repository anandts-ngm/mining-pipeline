"""The status bar's reading of the point under the pointer: beside its easting, northing and RL,
what is drawn there nearest the eye, by name, with a ground image's value in the cell holding
the point (never one between cells), a class image's class, a shell's quantity and level, and
for an image the page holds only the colours of, what it is; in English and in Mongolian."""

from __future__ import annotations

import base64

import numpy as np

from mining_pipeline.products.image_kinds import ImageKind
from mining_pipeline.products.scene_browser import render_scene_html
from mining_pipeline.products.scene_compose import ground_image
from tests.helpers.browser import before_first_draw, browser_result, require_browser
from tests.helpers.scenes import _scene

#: Four cells across and two up over the drape's 200 by 200 m, north row first; one has no value.
VALUES = np.array([[-120.5, 0.0, 35.25, 980.0], [12.0, np.nan, 7.5, 640.0]])
CLASSES = {1: ("#d62728", "Granite"), 2: ("#1f77b4", "Basalt")}


def _flat_terrain(cells: int = 13) -> dict:
    """Flat ground at RL 0, reaching 50 m beyond the drapes on every side."""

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


def _view() -> dict:
    scene = _scene()
    scene["terrain"] = _flat_terrain()
    extent = (-100, -100, 100, 100)
    colours = np.zeros((2, 4, 4), np.uint8)
    colours[...] = (90, 140, 200, 255)
    colours[1, 1, 3] = 0
    classes = np.zeros((2, 4, 4), np.uint8)
    classes[:, :2] = (214, 39, 40, 255)
    classes[:, 2:] = (31, 119, 180, 255)
    classes[0, 0, 3] = 0
    legend = {"kind": "classes", "classes": [{"colour": c, "label": t, "opacity": 1.0} for c, t in CLASSES.values()]}  # fmt: skip
    scene["surfaces"] = [
        {"name": "Reduced to the pole (nT)", "extent": list(extent), "category": "magnetics",
         **ground_image(colours, extent, values=VALUES, unit="nT")},
        {"name": "Geology: test map", "extent": list(extent), "visible_default": False,
         "legend": legend, **ground_image(classes, extent, classes=True)},
        {"name": "Sentinel-2 natural colour, 2025-05-28", "extent": list(extent), "visible_default": False,
         **ground_image(colours, extent, kind=ImageKind.PICTURE)},
    ]  # fmt: skip
    # The shell lies under the ground, which hides it until the ground is set to None.
    scene["bodies"][0]["vertices"] = base64.b64encode(
        np.array([[-100, -100, -40], [100, -100, -40], [100, 100, -40], [-100, 100, -40]], "<f4").tobytes()
    ).decode()  # fmt: skip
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
  await ready(()=>surfaces[0].status==='ready');
  result.cells=[await status(-75,50),await status(25,50),await status(75,-50),await status(-25,-50),await status(-75,-50)];
  result.cursor=document.querySelector('#coords .here').textContent;
  // A class image: the class its pixel's colour keys; a clear pixel has none.
  surfaceIndex=1;syncDrapeLists();draw();await ready(()=>surfaces[1].status==='ready');
  result.classes=[await status(-75,-50),await status(75,50),await status(-75,50)];
  // A picture holds only its colours.
  surfaceIndex=2;draw();await ready(()=>surfaces[2].status==='ready');result.picture=await status(0,0);
  // Beyond the drape the grey relief is drawn; with the ground not drawn, the shell beneath.
  result.relief=await status(125,125);
  groundOpacity=0;draw();result.shell=await status(0,0);groundOpacity=1;
  // Over nothing the bar says nothing more than the point.
  cursorAt=[2,innerHeight-40];readCursor();result.empty=[document.querySelector('#coords .value'),document.querySelector('#coords .here'),document.getElementById('coords').textContent.includes('Cursor: —')];
  // In Mongolian.
  SceneI18n.set('mn');surfaceIndex=0;draw();await ready(()=>surfaces[0].status==='ready');result.mongolian=[await status(25,50),await status(-25,-50),await status(125,125)];
  surfaceIndex=2;draw();await ready(()=>surfaces[2].status==='ready');result.mongolian.push(await status(0,0));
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
    name = "Reduced to the pole (nT)"
    # Each cell's own value, to the decimals its step resolves, in its unit; a blank cell none.
    assert result["cells"] == [
        f"{name}: -120.5 nT",
        f"{name}: 35.3 nT",
        f"{name}: 640.0 nT",
        f"{name}: no value here",
        f"{name}: 12.0 nT",
    ]
    assert result["cursor"].startswith("Cursor: E ")
    assert result["classes"] == [
        "Geology: test map: Granite",
        "Geology: test map: Basalt",
        "Geology: test map: no value here",
    ]
    assert result["picture"] == "Sentinel-2 natural colour, 2025-05-28: image"
    assert result["relief"] == "Terrain"
    assert result["shell"] == "Chargeability ≥ 12.5 mV/V"
    assert result["empty"] == [None, None, True]
    assert result["mongolian"] == [
        "Туйлд шилжүүлсэн орон (nT): 35.3 nT",
        "Туйлд шилжүүлсэн орон (nT): энд утга алга",
        "Газрын гадарга",
        "Sentinel-2 бодит өнгө, 2025-05-28: зураг",
    ]


DEPTHS = r"""
window.addEventListener('load',()=>setTimeout(async()=>{
 const result={};
 const sleep=ms=>new Promise(resolve=>setTimeout(resolve,ms));
 const ready=async test=>{for(let k=0;k<100&&!test();k++)await sleep(30);};
 try{
  panels.show(null);camera.orient(0,0);draw();await ready(()=>surfaces[0].status==='ready');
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
    scene["bodies"][0]["vertices"] = base64.b64encode(
        np.array([[-150, -100, -40], [150, -100, -40], [150, 100, -40], [-150, 100, -40]], "<f4").tobytes()
    ).decode()  # fmt: skip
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
