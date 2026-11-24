"""The deposit-hypothesis bodies glow (the owner's request of 24 November 2026): every body shown
when the page opens, each in its leading deposit model's colour, the stronger its evidence the
brighter its glow and halo, none for evidence below 3 or for a body barren ground leads."""

from __future__ import annotations

import numpy as np

from mining_pipeline.core.datasets.scientific_scene import encode_display_surface
from mining_pipeline.products import color_ramps
from mining_pipeline.products.image_kinds import ImageKind
from mining_pipeline.products.scene_browser import render_scene_html
from mining_pipeline.products.scene_compose import ground_image
from mining_pipeline.products.scene_deposits import body_colour, evidence_band
from tests.helpers.browser import before_first_draw, browser_result, require_browser
from tests.test_scene_opening import _licence, _terrain

#: Each body's leading deposit model's Bayes factor against barren ground, whether its run ranks
#: barren ground first, and where it lies, one beside the other under flat ground.
BODIES = [(180.0, False), (58.0, False), (9.5, False), (1.8, False), (40.0, True)]
RADIUS = 70.0
DEPTH = -120.0


def _sphere(centre, radius, n=24):
    u, v = np.meshgrid(
        np.linspace(0, 2 * np.pi, n, endpoint=False), np.linspace(0, np.pi, n // 2 + 1)
    )
    points = np.stack([np.cos(u) * np.sin(v), np.sin(u) * np.sin(v), np.cos(v)], -1).reshape(-1, 3)
    faces = []
    for row in range(n // 2):
        for column in range(n):
            a, b = row * n + column, row * n + (column + 1) % n
            faces += [[a, a + n, b], [b, a + n, b + n]]
    return np.asarray(centre) + radius * points, np.array(faces)


def _model(factor: float, barren: bool) -> dict:
    return {
        "rank": 2 if barren else 1,
        "model": "porphyry_cu_mo",
        "label": "Porphyry Cu-Mo(-Au) stockwork",
        "barren": False,
        "bayes_factor_vs_barren": factor,
        "factor_text": f"{factor:g}",
        "relative_weight": 0.2 if barren else 0.7,
    }


def _scene() -> dict:
    scene = _licence()
    _terrain(scene)
    rgba = np.zeros((10, 20, 4), np.uint8)
    rgba[...] = (110, 110, 110, 255)
    scene["surfaces"] = [{"name": "Ground", "extent": [-1000, -500, 1000, 500], **ground_image(rgba, (-1000, -500, 1000, 500), kind=ImageKind.PICTURE)}]  # fmt: skip
    scene["ground_opacity_over_solids"] = 0.3
    base, bodies = scene["bodies"][0], []
    for k, (factor, barren) in enumerate(BODIES):
        barren_model = {**_model(1.0, False), "model": "barren_lithology", "label": "Barren rock unit", "barren": True, "rank": 1 if barren else 2}  # fmt: skip
        leading = _model(factor, barren)
        deposit = {
            "run": "hypotheses", "target": f"mag B{k}", "body": f"B{k}", "area": None,
            "rank": k + 1, "ranked": len(BODIES), "method": "magnetic", "model": "mag: model",
            "level": 0.01, "unit": "SI", "level_basis": "P90", "cells": 10, "cell_m": 25.0,
            "volume_m3": 1.0e6, "depth_from_m": 50.0, "depth_to_m": 190.0,
            "evidence": evidence_band(factor, barren), "leading": leading,
            "top": barren_model if barren else leading, "barren_weight": 0.25,
            "models": [leading, barren_model],
        }  # fmt: skip
        points, faces = _sphere((-700.0 + 350.0 * k, 0.0, DEPTH), RADIUS)
        bodies.append({
            **{key: value for key, value in base.items() if key not in ("vertices", "faces")},
            "name": f"B{k}", "node_id": f"deposit:{k}", "quantity": "deposit_body",
            "level_kind": "absolute", "colour": list(body_colour("porphyry_cu_mo", barren)),
            "visible_default": True, "leading": True, "scope": "Deposit hypotheses: hypotheses",
            "scope_method": "deposit hypotheses", "deposit": deposit,
            **encode_display_surface(points, faces),
        })  # fmt: skip
    scene["bodies"] = bodies
    return scene


GLOW = r"""
window.addEventListener('load',()=>setTimeout(()=>{
 const result={};
 const done=()=>{const out=document.createElement('pre');out.id='glow';out.textContent=JSON.stringify(result);document.body.append(out);};
 const wait=()=>{try{const ground=surfaces[surfaceIndex];if(!ground||ground.status!=='ready'){draw();setTimeout(wait,20);return;}
  showGround=showFloor=false;camera.orient(0,0);camera.frame([0-O[0],0-O[1],(__DEPTH__-O[2])*vexag],900);
  result.opened=S.bodies.map((_,i)=>visible[i]);
  result.ticks=[...document.querySelectorAll('#layers-deposits input[data-i]')].map(t=>t.checked);
  // How much each body's halo brightens a ring of the screen just outside its silhouette (the
  // picture with the bodies shown less the picture with them hidden), and how bright the body is
  // drawn over its disc.
  const read=()=>{draw();const data=new Uint8Array(canvas.width*canvas.height*4);gl.readPixels(0,0,canvas.width,canvas.height,gl.RGBA,gl.UNSIGNED_BYTE,data);
   const at=(x,y)=>{const i=4*((canvas.height-1-Math.round(y))*canvas.width+Math.round(x));return data[i]+data[i+1]+data[i+2];};
   const around=(c,r)=>{let sum=0;for(let k=0;k<12;k++){const a=k*Math.PI/6;sum+=at(c.x+r*Math.cos(a),c.y+r*Math.sin(a));}return sum/12;};
   return S.bodies.map((_,i)=>{const x=-700+350*i,c=project(x,0,__DEPTH__),edge=project(x+__RADIUS__,0,__DEPTH__),r=Math.hypot(edge.x-c.x,edge.y-c.y);
    return {ring:around(c,r+5),disc:(at(c.x,c.y)+around(c,0.35*r)+around(c,0.7*r)+around(c,0.9*r))/4};});};
  const shown=read();S.bodies.forEach((_,i)=>{visible[i]=false;});const hidden=read();S.bodies.forEach((_,i)=>{visible[i]=true;});
  result.ring=shown.map((s,i)=>s.ring-hidden[i].ring);result.disc=shown.map(s=>s.disc);
  updateLegend();result.legend=document.getElementById('legend-layers').textContent;
  result.swatches=[...document.querySelectorAll('#legend-layers .sw')].map(s=>s.className);
  result.glError=gl.getError();
 }catch(e){result.error=String(e&&e.stack||e);}
 done();};
 wait();
},300));
""".replace("__DEPTH__", str(DEPTH)).replace("__RADIUS__", str(RADIUS))


def test_every_body_opens_shown_and_glows_by_its_evidence(tmp_path):
    browser = require_browser("the deposit bodies' glow")
    page = before_first_draw(render_scene_html(_scene()), GLOW)
    result = browser_result(browser, tmp_path, page, "glow", window="1200,800", budget_ms=6000)
    assert "error" not in result and result["glError"] == 0, result
    assert all(result["opened"]) and result["ticks"] == [True] * len(BODIES), result
    very_strong, strong, positive, weak, barren = result["ring"]
    # The halo: brightest for very strong evidence, then strong, then positive; none below 3
    # and none where barren ground leads.
    assert very_strong > strong > positive > 30, result["ring"]
    assert abs(weak) <= 6 and abs(barren) <= 6, result["ring"]
    # The body itself: the stronger its evidence the brighter it is drawn, a body that glows
    # brighter than one drawn matte; barren ground's the dimmest of all.
    disc = result["disc"]
    assert disc[0] > disc[1] > disc[2] > disc[3] > disc[4], disc
    # The legend names the model shown, the bodies barren ground leads and the glow's bands, the
    # model's swatch glowing.
    for words in (
        "Deposit-hypothesis bodies (5)",
        "Porphyry Cu-Mo(-Au) stockwork (4)",
        "Barren ground ranked first: dim grey, no glow (1)",
        "Kass and Raftery, 1995",
        "brightest above 150 (very strong)",
    ):
        assert words in result["legend"], (words, result["legend"])
    assert "sw glow" in result["swatches"], result["swatches"]
    assert color_ramps.DEPOSIT_MODEL_COLOURS["porphyry_cu_mo"]
