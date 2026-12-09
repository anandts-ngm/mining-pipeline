"""Depth in the 3-D view: surfaces that share faces are drawn in a fixed order rather than
fighting over their pixels as the camera moves (z-fighting), and the near plane follows the
drawn scene, so depth is resolved finely at licence scale."""

from __future__ import annotations

import base64
import json

import numpy as np

from mining_pipeline.core.datasets.scientific_scene import encode_display_surface
from mining_pipeline.products.scene_browser import render_scene_html
from mining_pipeline.products.scene_compose import ground_image
from tests.helpers.browser import (
    before_first_draw,
    browser_result,
    require_browser,
    require_node,
    run_product_script,
)
from tests.helpers.scenes import _scene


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


def _cube(centre, half):
    corners = np.array([[x, y, z] for z in (-1, 1) for y in (-1, 1) for x in (-1, 1)], float)
    faces = [[0, 2, 1], [1, 2, 3], [4, 5, 6], [5, 7, 6], [0, 1, 4], [1, 5, 4],
             [2, 6, 3], [3, 6, 7], [0, 4, 2], [2, 4, 6], [1, 3, 5], [3, 7, 5]]  # fmt: skip
    return np.asarray(centre) + half * corners, np.array(faces)


def _shell(name, level, colour, points, faces, **extra):
    return {
        "name": name,
        "quantity": "chargeability",
        "level": level,
        "unit": "mV/V",
        "level_kind": "absolute",
        "scope": "ip: IP_3D",
        "colour": colour,
        "parts": [],
        **encode_display_surface(points, faces),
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
    """Two shells of one inversion on the same faces (a chargeable threshold and a percentile
    level that fell together, or a solid's cut shared by every level): the higher level is drawn
    on every pixel of them, in every frame, not a speckle of both."""

    scene = _scene()
    scene["drillholes"], scene["geology"] = [], []
    points, faces = _cube((0, 0, 0), 60.0)
    scene["bodies"] = [
        _shell("low", 5.0, [0.9, 0.1, 0.1], points, faces),
        _shell("high", 8.0, [0.1, 0.1, 0.9], points, faces),
    ]
    for counts in _frames(tmp_path, scene):
        assert counts["red"] == 0 and counts["blue"] > 1500, counts


def test_a_shell_over_the_deposit_body_it_lies_on_covers_or_tints_it_alike_everywhere(tmp_path):
    """A deposit-hypothesis body and its inversion's shell on the same faces, the shell switched on
    by the reader (the view opens with it hidden): drawn solid, the shell covers every pixel of the
    body, in every frame; at an opacity of bodies and shells the reader lowered, both are
    see-through and every pixel mixes them alike."""

    scene = _scene()
    scene["drillholes"], scene["geology"] = [], []
    points, faces = _cube((0, 0, 0), 60.0)
    lead = {"rank": 1, "model": "porphyry_mo", "label": "Porphyry Mo(-W-Cu) stockwork, low fluorine", "barren": False, "bayes_factor_vs_barren": 30.0, "factor_text": "30", "relative_weight": 0.6}  # fmt: skip
    deposit = {"run": "hyp", "target": "t", "body": "IP3D-01", "area": None, "rank": 1, "ranked": 1, "shown": True, "method": "electrical", "model": "ip", "level": 5.0, "unit": "mV/V", "level_basis": "P90", "cells": 10, "cell_m": 25.0, "volume_m3": 1.0, "depth_from_m": 0.0, "depth_to_m": 100.0, "leading": lead, "top": lead, "barren_weight": 0.1, "models": [lead]}  # fmt: skip
    scene["bodies"] = [
        _shell("shell", 5.0, [0.9, 0.1, 0.1], points, faces),
        {
            **_shell("IP3D-01", 5.0, [0.1, 0.1, 0.9], points, faces),
            "quantity": "deposit_body",
            "node_id": "body-node",
            "deposit": deposit,
            "scope": "hyp",
        },
    ]
    for counts in _frames(tmp_path, scene):
        # Both solid: the shell's red on every pixel, never a speckle of the body's blue.
        assert counts["blue"] == 0 and counts["red"] > 1500, counts
    for counts in _frames(tmp_path, scene, "bodyAlpha=0.4;"):
        # The body's blue and the shell's red, both at 40 %: neither colour alone on any pixel.
        assert counts["red"] == 0 and counts["blue"] == 0 and counts["other"] > 1500, counts


def _ground_scene():
    """Flat ground under a red image, and a body whose top lies on it."""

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
    rgba = np.zeros((4, 4, 4), np.uint8)
    rgba[...] = (230, 40, 40, 255)
    scene["surfaces"] = [{"name": "Ground", "extent": [-100, -100, 100, 100], **ground_image(rgba, (-100, -100, 100, 100))}]  # fmt: skip
    scene["ground_opacity_over_solids"] = 0.3
    top = np.array([[-60, -60, 0], [60, -60, 0], [60, 60, 0], [-60, 60, 0]], float)
    scene["bodies"] = [_shell("top", 5.0, [0.1, 0.1, 0.9], top, np.array([[0, 1, 2], [0, 2, 3]]))]
    return scene


def test_the_ground_drawn_over_a_body_tints_its_top_alike_everywhere(tmp_path):
    """A body whose top lies on the ground: the ground drawn over it at its opacity tints every
    pixel of the top, in every frame."""

    for counts in _frames(tmp_path, _ground_scene()):
        # 30 % of the ground's red over the body's blue: never the body's blue alone.
        assert counts["blue"] == 0 and counts["other"] + counts["red"] > 1500, counts
