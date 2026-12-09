"""The 3-D view's picture is antialiased: a solid body's slanted edge steps through the shades
between the body and what lies behind it."""

from __future__ import annotations

import json
import math

import numpy as np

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
  showGround=showFloor=false;const context=canvas.getContext('webgl2');
  const pixels=()=>{draw();const data=new Uint8Array(canvas.width*canvas.height*4);context.readPixels(0,0,canvas.width,canvas.height,context.RGBA,context.UNSIGNED_BYTE,data);return data;};
  const at=(data,x,y)=>{const i=4*((canvas.height-1-y)*canvas.width+x);return [data[i],data[i+1],data[i+2]];};
  __SCRIPT__
  result.glError=context.getError();
 }catch(e){result.error=String(e&&e.stack||e);}
 const out=document.createElement('pre');out.id='__NAME__';out.textContent=JSON.stringify(result);document.body.append(out);
},300));
""".replace("__SCRIPT__", script).replace("__NAME__", name)


def _result(browser, tmp_path, page: str, name: str) -> dict:
    path = tmp_path / f"{name}.html"
    url = path.as_uri()
    result = browser_result(browser, tmp_path, page, name, path=path, url=url)
    assert "error" not in result and result["glError"] == 0, result
    return result


def test_a_solid_bodys_slanted_edge_is_antialiased(tmp_path):
    """A solid body's edge slanted across the pixels is smoothed: from row to row the pixels about
    it take the graded values of how far the edge has moved across them, where a staircase repeats
    one step of the body's colour and the background, its outline between them. The canvas's
    multisampling smooths it."""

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
    result = _result(browser, tmp_path, page, "edge-result")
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
