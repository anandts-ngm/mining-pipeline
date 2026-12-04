"""The 3-D view's screen passes: the ambient occlusion darkens a face where solids close over it
and leaves an open face its colour, and a solid body's slanted edge is antialiased, by the page's
own WebGL and by three.js (?engine=three)."""

from __future__ import annotations

import json
import math

import numpy as np
import pytest

from mining_pipeline.core.datasets.scientific_scene import encode_display_surface
from mining_pipeline.products.scene_browser import render_scene_html
from tests.helpers.browser import FIRST_DRAW, browser_result, require_browser
from tests.helpers.scenes import _scene


def _rectangle(corners):
    return np.array(corners, float), np.array([[0, 1, 2], [0, 2, 3]])


def _checks(script: str, name: str) -> str:
    return r"""
window.addEventListener('load',()=>setTimeout(()=>{
 const result={};
 try {
  showGround=showFloor=false;const context=engineName==='three'?canvas.getContext('webgl2'):gl;result.engine=engineName;
  const pixels=()=>{draw();const data=new Uint8Array(canvas.width*canvas.height*4);context.readPixels(0,0,canvas.width,canvas.height,context.RGBA,context.UNSIGNED_BYTE,data);return data;};
  const at=(data,x,y)=>{const i=4*((canvas.height-1-y)*canvas.width+x);return [data[i],data[i+1],data[i+2]];};
  __SCRIPT__
  result.glError=context.getError();
 }catch(e){result.error=String(e&&e.stack||e);}
 const out=document.createElement('pre');out.id='__NAME__';out.textContent=JSON.stringify(result);document.body.append(out);
},300));
""".replace("__SCRIPT__", script).replace("__NAME__", name)


def _result(browser, tmp_path, page: str, name: str, engine: str) -> dict:
    path = tmp_path / f"{name}.html"
    url = path.as_uri() + ("?engine=three" if engine == "three" else "")
    result = browser_result(browser, tmp_path, page, name, path=path, url=url)
    assert "error" not in result and result["glError"] == 0, result
    assert result["engine"] == engine, result
    return result


@pytest.mark.parametrize("engine", ["webgl", "three"])
def test_occlusion_darkens_an_inside_corner_and_leaves_an_open_face(tmp_path, engine):
    browser = require_browser("ambient occlusion")
    scene = _scene()
    scene["drillholes"], scene["geology"] = [], []
    base = scene["bodies"][0]
    # A floor 80 m square with a wall 60 m high standing on its north edge, so the floor meets the
    # wall in an inside corner, and a second floor of the same size 110 m east with nothing on it.
    floor = _rectangle([[-40, -80, 0], [40, -80, 0], [40, 0, 0], [-40, 0, 0]])
    wall = _rectangle([[-40, 0, 0], [40, 0, 0], [40, 0, 60], [-40, 0, 60]])
    lone = _rectangle([[70, -80, 0], [150, -80, 0], [150, 0, 0], [70, 0, 0]])
    scene["bodies"] = [
        {**base, "name": name, "colour": [0.7, 0.7, 0.7], **encode_display_surface(*shape)}
        for name, shape in (("Floor", floor), ("Wall", wall), ("Lone floor", lone))
    ]
    # Seen from the south and above, 400 m off: the occlusion reaches 5 % of that, 20 m, so the
    # floor 3 m from the wall lies in its reach and the floor 60 m from it does not.
    points = {"corner": (0, -3, 0), "open": (0, -60, 0), "lone": (110, -60, 0)}
    script = """
  camera.place({target:[40,-40,0],yaw:0,pitch:0.9,distance:400,shift:[0,0]});
  const data=pixels();
  result.pixels=Object.fromEntries(Object.entries(__POINTS__).map(([k,[e,n,z]])=>{const p=project(e,n,z);return [k,at(data,Math.round(p.x),Math.round(p.y))];}));
""".replace("__POINTS__", json.dumps(points))
    page = render_scene_html(scene).replace(
        FIRST_DRAW, _checks(script, "occlusion-result") + FIRST_DRAW
    )
    result = _result(browser, tmp_path, page, "occlusion-result", engine)
    corner, open_, lone_ = (
        np.array(result["pixels"][k], float) for k in ("corner", "open", "lone")
    )
    # The floor beyond the occlusion's reach is drawn as the floor nothing stands on.
    assert np.abs(open_ - lone_).max() <= 1, result
    # In the corner the wall hides much of the sky: the floor there is clearly darker. three.js
    # mixes the occlusion into the light at half the page's share, so its corner darkens about
    # half as much (0.94 of the open floor, measured).
    assert corner.mean() <= (0.9 if engine == "webgl" else 0.95) * lone_.mean(), result


@pytest.mark.parametrize("engine", ["webgl", "three"])
def test_a_solid_bodys_slanted_edge_is_antialiased(tmp_path, engine):
    """A solid body's edge slanted across the pixels is smoothed: from row to row the pixels about
    it take the graded values of how far the edge has moved across them, where a staircase repeats
    one step of the body's colour and the background, its outline between them. The page's own
    WebGL smooths it by FXAA, three.js by the canvas's multisampling."""

    browser = require_browser("antialiasing")
    scene = _scene()
    scene["drillholes"], scene["geology"] = [], []
    turn = math.radians(10)
    rotation = np.array([[math.cos(turn), -math.sin(turn)], [math.sin(turn), math.cos(turn)]])
    square = np.array([[-60, -60], [60, -60], [60, 60], [-60, 60]], float) @ rotation.T
    points = np.column_stack([square, np.zeros(4)])
    scene["bodies"] = [
        {
            **scene["bodies"][0],
            "name": "Slab",
            "colour": [0.9, 0.9, 0.9],
            **encode_display_surface(points, np.array([[0, 1, 2], [0, 2, 3]])),
        }
    ]
    # Each row crossing the square's west edge (between its corners 3 and 0, away from both) is
    # read from 8 pixels outside the edge to 8 inside it.
    west = [points[3].tolist(), points[0].tolist()]
    script = """
  camera.orient(0,0);const data=pixels();
  const [a,b]=__WEST__.map(([e,n,z])=>project(e,n,z));
  result.rows=[];
  for(let y=Math.ceil(Math.min(a.y,b.y))+6;y<=Math.floor(Math.max(a.y,b.y))-6;y++){
   const x=Math.round(a.x+(b.x-a.x)*(y-a.y)/(b.y-a.y)),row=[];
   for(let dx=-8;dx<=8;dx++)row.push(at(data,x+dx,y)[1]);
   result.rows.push(row);}
""".replace("__WEST__", json.dumps(west))
    page = render_scene_html(scene).replace(FIRST_DRAW, _checks(script, "edge-result") + FIRST_DRAW)
    result = _result(browser, tmp_path, page, "edge-result", engine)
    rows = np.array(result["rows"])
    assert len(rows) > 40, result
    # Each row read from the same place about the edge, less the background at its outer end (the
    # backdrop is a gradient): a staircase gives a handful of patterns, one for each place the
    # edge's step can fall in, an antialiased edge a pattern for nearly every row.
    patterns = len({tuple(row) for row in rows - rows[:, :1]})
    assert patterns >= 0.5 * len(rows), (patterns, len(rows))
    # Away from the edge each side keeps its colour: the body exactly as lit.
    assert len(set(rows[:, -1])) == 1, rows[:, -1]
    # Most rows hold a pixel between the backdrop's value and the body's, where the edge covers
    # part of it; without smoothing every pixel is one or the other (three.js darkens no
    # silhouette between them, so this alone tells its multisampling from none: 0.70 of the rows
    # with it, none without). Four samples a pixel leave a row without one where the edge passes
    # between samples.
    backdrop, body = rows[:, :1], rows[:, -1:]
    between = (rows > backdrop + 3) & (rows < body - 3)
    assert between.any(axis=1).mean() > 0.5, rows
