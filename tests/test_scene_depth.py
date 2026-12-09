"""Depth in the 3-D view: bodies drawn on the same model cells, whose faces coincide, are drawn
in a fixed order rather than fighting over their pixels as the camera moves (z-fighting), and the
near plane follows the drawn scene, so depth is resolved finely at licence scale."""

from __future__ import annotations

import base64
import json

import numpy as np

from mining_pipeline.products.scene_browser import render_scene_html
from mining_pipeline.products.scene_compose import cell_record
from tests.helpers.browser import (
    before_first_draw,
    browser_result,
    require_browser,
    require_node,
    run_product_script,
)
from tests.helpers.scenes import _scene
from tests.test_scene_frame_and_ground import _cells


def test_the_near_plane_follows_the_drawn_box_when_the_eye_is_outside_it(tmp_path):
    node = require_node("the camera's depth range")
    box = [[x, y, z] for x in (-1000, 1000) for y in (-1000, 1000) for z in (-500, 100)]
    checks = f"""
const box={json.dumps(box)};
const outside=SceneCamera.depthRange([0,-11000,100],box,11000);
const inside=SceneCamera.depthRange([0,0,0],box,300);
console.log(JSON.stringify({{outside,inside}}));
"""
    result = run_product_script(node, tmp_path, "viewer/scene_camera.js", checks)
    ranges = json.loads(result.stdout.strip().splitlines()[-1])
    # 10 km outside the box: the near plane at half that distance, not a thousandth of the
    # pivot's 11 km, so depth a licence away resolves to millimetres rather than to a metre.
    assert ranges["outside"]["near"] == 5000
    # Inside the box: a thousandth of the distance or a ten-thousandth of the far plane.
    far = ranges["inside"]["far"]
    assert ranges["inside"]["near"] == max(0.3, far * 1e-4)


def _shell(name, level, colour, cells, **extra):
    return {
        "name": name,
        "quantity": "chargeability",
        "level": level,
        "unit": "mV/V",
        "level_kind": "absolute",
        "scope": "ip: IP_3D",
        "colour": colour,
        "parts": [],
        "cell_mask": cells,
        **extra,
    }


#: Three frames a hundredth of a degree apart: the pixels of the shared faces counted as red or blue alone
#: (one channel three times the other, whatever the shading) or as a mix of the two.
FRAMES = r"""
window.addEventListener('load',()=>setTimeout(()=>{
 const result={};
 try{
  showGround=showFloor=false;__SETUP__
  const frame=turn=>{camera.rotate(turn,0);draw();const data=new Uint8Array(canvas.width*canvas.height*4);canvas.getContext('webgl2').readPixels(0,0,canvas.width,canvas.height,WebGL2RenderingContext.RGBA,WebGL2RenderingContext.UNSIGNED_BYTE,data);
   const p=project(0,0,0),counts={red:0,blue:0,other:0};
   for(let dy=-40;dy<=40;dy+=2)for(let dx=-40;dx<=40;dx+=2){const x=Math.round(p.x+dx),y=canvas.height-1-Math.round(p.y+dy),i=4*(y*canvas.width+x);
    const [r,g,b]=[data[i],data[i+1],data[i+2]];counts[r>3*b?'red':b>3*r?'blue':'other']++;}
   return counts;};
  result.frames=[frame(0),frame(0.02),frame(0.02)];
  result.glError=canvas.getContext('webgl2').getError();
 }catch(e){result.error=String(e&&e.stack||e);}
 const out=document.createElement('pre');out.id='depth-result';out.textContent=JSON.stringify(result);document.body.append(out);
},300));
"""


def _frames(tmp_path, scene, setup: str = ""):
    browser = require_browser("surfaces that share faces")
    page = before_first_draw(render_scene_html(scene), FRAMES.replace("__SETUP__", setup))
    result = browser_result(browser, tmp_path, page, "depth-result", window="900,700")
    assert "error" not in result and result["glError"] == 0, result
    return result["frames"]


def test_coincident_shells_of_one_inversion_are_drawn_higher_level_first(tmp_path):
    """Two shells of one inversion holding the same cells (a chargeable threshold and a
    percentile level that fell together, or the cells every level holds): the higher level is
    drawn on every pixel of them, in every frame, not a speckle of both."""

    scene = _scene()
    scene["drillholes"], scene["geology"] = [], []
    cells = _cells((0.0, 0.0, 0.0), 60.0, 20.0)
    scene["bodies"] = [
        _shell("low", 5.0, [0.9, 0.1, 0.1], cells),
        _shell("high", 8.0, [0.1, 0.1, 0.9], cells),
    ]
    for counts in _frames(tmp_path, scene):
        assert counts["red"] == 0 and counts["blue"] > 1500, counts


def test_a_deposit_body_over_the_shell_it_lies_on_covers_or_tints_it_alike_everywhere(tmp_path):
    """A deposit-hypothesis body and its inversion's shell on the same cells, both shown as the
    view opens: drawn solid, the body covers every pixel of the shell, in every frame, so the
    body reads where it lies on its shell; at an opacity of bodies and shells the reader lowered,
    both are see-through and every pixel mixes them alike."""

    scene = _scene()
    scene["drillholes"], scene["geology"] = [], []
    cells = _cells((0.0, 0.0, 0.0), 60.0, 20.0)
    lead = {"rank": 1, "model": "porphyry_mo", "label": "Porphyry Mo(-W-Cu) stockwork, low fluorine", "barren": False, "bayes_factor_vs_barren": 30.0, "factor_text": "30", "relative_weight": 0.6}  # fmt: skip
    deposit = {"run": "hyp", "target": "t", "body": "IP3D-01", "area": None, "rank": 1, "ranked": 1, "shown": True, "method": "electrical", "model": "ip", "level": 5.0, "unit": "mV/V", "level_basis": "P90", "cells": 10, "cell_m": 25.0, "volume_m3": 1.0, "depth_from_m": 0.0, "depth_to_m": 100.0, "leading": lead, "top": lead, "barren_weight": 0.1, "models": [lead]}  # fmt: skip
    scene["bodies"] = [
        _shell("shell", 5.0, [0.9, 0.1, 0.1], cells),
        {
            **_shell("IP3D-01", 5.0, [0.1, 0.1, 0.9], cells),
            "quantity": "deposit_body",
            "node_id": "body-node",
            "deposit": deposit,
            "scope": "hyp",
        },
    ]
    for counts in _frames(tmp_path, scene):
        # Both solid: the body's blue on every pixel, never a speckle of the shell's red.
        assert counts["red"] == 0 and counts["blue"] > 1500, counts
    for counts in _frames(tmp_path, scene, "bodyAlpha=0.4;"):
        # The body's blue and the shell's red, both at 40 %: neither colour alone on any pixel.
        assert counts["red"] == 0 and counts["blue"] == 0 and counts["other"] > 1500, counts


def _ground_scene():
    """Flat ground, and a body whose top lies on it: 20 m cells from 60 m west to 60 m east and
    south to north, from 20 m below the ground up to it."""

    scene = _scene()
    scene["drillholes"], scene["geology"] = [], []
    cells = 21
    scene["terrain"] = {
        "nx": cells,
        "ny": cells,
        "extent": [-100, -100, 100, 100],
        "z": base64.b64encode(np.full(cells * cells, 0.0, dtype="<f4").tobytes()).decode(),
        "observed_valid": [True] * (cells * cells),
        "derived_interpolated": [False] * (cells * cells),
        "min": 0.0,
        "max": 0.0,
    }
    scene["ground_opacity_over_solids"] = 0.3
    top = [
        (x, y, -10.0) for x in np.arange(-50.0, 60.0, 20.0) for y in np.arange(-50.0, 60.0, 20.0)
    ]
    scene["bodies"] = [_shell("top", 5.0, [0.1, 0.1, 0.9], cell_record(top, 20.0))]
    return scene


#: Three frames a hundredth of a degree apart: how many pixels over the body's top are drawn as
#: they are with the ground not drawn (within 3 of each channel), and how many are not.
TINTED = r"""
window.addEventListener('load',()=>setTimeout(()=>{
 const result={};
 const wait=()=>{try{draw();if(three?.pending()!==0){setTimeout(wait,20);return;}
  showFloor=false;
  const pixels=()=>{draw();const data=new Uint8Array(canvas.width*canvas.height*4);canvas.getContext('webgl2').readPixels(0,0,canvas.width,canvas.height,WebGL2RenderingContext.RGBA,WebGL2RenderingContext.UNSIGNED_BYTE,data);return data;};
  const frame=turn=>{camera.rotate(turn,0);const over=pixels();const opacity=groundOpacity;groundOpacity=0;const bare=pixels();groundOpacity=opacity;
   const p=project(0,0,0),counts={alone:0,tinted:0};
   for(let dy=-40;dy<=40;dy+=2)for(let dx=-40;dx<=40;dx+=2){const x=Math.round(p.x+dx),y=canvas.height-1-Math.round(p.y+dy),i=4*(y*canvas.width+x);
    counts[[0,1,2].every(c=>Math.abs(over[i+c]-bare[i+c])<=3)?'alone':'tinted']++;}
   return counts;};
  result.frames=[frame(0),frame(0.02),frame(0.02)];
  result.glError=canvas.getContext('webgl2').getError();
 }catch(e){result.error=String(e&&e.stack||e);}
 const out=document.createElement('pre');out.id='tinted-result';out.textContent=JSON.stringify(result);document.body.append(out);};
 wait();
},300));
"""


def test_the_ground_drawn_over_a_body_tints_its_top_alike_everywhere(tmp_path):
    """A body whose top lies on the ground: the grey relief drawn over it at its opacity tints
    every pixel of the top, in every frame."""

    browser = require_browser("the ground over a body's top")
    page = before_first_draw(render_scene_html(_ground_scene()), TINTED)
    result = browser_result(browser, tmp_path, page, "tinted-result", window="900,700")
    assert "error" not in result and result["glError"] == 0, result
    for counts in result["frames"]:
        # 30 % of the ground over the body: never the body alone.
        assert counts["alone"] == 0 and counts["tinted"] > 1500, counts
