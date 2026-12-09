"""The deposit-hypothesis bodies glow (the owner's requests of 24 and 30 November 2026): every body
shown when the page opens, each filled in the colour of the quantity it was found in (the owner's
choice of 7 December 2026), its leading deposit model's colour on its label's dot, glowing in one
white as strongly as that model's Bayes factor against barren ground, none below 3, and solid
whether it glows or not when the page opens (the owner's request of 9 December 2026); a body whose
run ranks barren ground first is filled like the rest and glows by the same rule. Colour bodies by
deposit model, under Display and on when the page opens (the owner's request of 9 December 2026),
fills them in their models' colours. Lowering the opacity of bodies and shells draws them
see-through, still glowing; a body drawn as a ghost while another is isolated glows not at all."""

from __future__ import annotations

import json

import numpy as np

from mining_pipeline.core.datasets.scientific_scene import encode_display_surface
from mining_pipeline.core.interpretation.deposit_bands import evidence_band, glow_band
from mining_pipeline.products import color_ramps
from mining_pipeline.products.image_kinds import ImageKind
from mining_pipeline.products.scene_browser import render_scene_html
from mining_pipeline.products.scene_compose import ground_image
from mining_pipeline.products.scene_deposits import body_fill, model_colour
from tests.helpers.browser import (
    before_first_draw,
    browser_result,
    require_browser,
    require_node,
    run_product_script,
)

#: Each body's leading deposit model, its Bayes factor against barren ground, whether its run
#: ranks barren ground first and the kind of body, one beside the other under flat ground: magnetic
#: bodies with very strong, strong, positive and weak evidence and a deposit model first; with
#: positive and weak evidence and barren ground first; and a chargeable body intrusion-related
#: gold leads with very strong evidence.
BODIES = [
    ("porphyry_cu_mo", 180.0, False, "magnetic"),
    ("porphyry_cu_mo", 58.0, False, "magnetic"),
    ("porphyry_cu_mo", 9.5, False, "magnetic"),
    ("porphyry_cu_mo", 1.8, False, "magnetic"),
    ("porphyry_cu_mo", 9.5, True, "magnetic"),
    ("porphyry_cu_mo", 1.8, True, "magnetic"),
    ("intrusion_related_gold", 180.0, False, "electrical"),
]
QUANTITIES = {"magnetic": "susceptibility", "electrical": "chargeability"}
RADIUS = 60.0
SPACING = 240.0
FIRST = -720.0
DEPTH = -120.0


def saturation(rgb: np.ndarray) -> np.ndarray:
    """Each colour's saturation: the spread of its channels over its brightest, which the light's
    fall across a matte body leaves nearly alone, so a glow's whitening reads in it whatever the
    body's colour."""

    return (rgb.max(axis=1) - rgb.min(axis=1)) / np.maximum(rgb.max(axis=1), 1)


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


def _model(model: str, factor: float, barren: bool) -> dict:
    return {
        "rank": 2 if barren else 1,
        "model": model,
        "label": "Intrusion-related gold (reduced)" if model == "intrusion_related_gold" else
        "Porphyry Cu-Mo(-Au) stockwork",
        "barren": False,
        "bayes_factor_vs_barren": factor,
        "factor_text": f"{factor:g}",
        "relative_weight": 0.2 if barren else 0.7,
    }  # fmt: skip


def _scene() -> dict:
    from tests.test_scene_opening import _licence, _terrain

    scene = _licence()
    _terrain(scene)
    rgba = np.zeros((10, 20, 4), np.uint8)
    rgba[...] = (110, 110, 110, 255)
    scene["surfaces"] = [{"name": "Ground", "extent": [-1000, -500, 1000, 500], **ground_image(rgba, (-1000, -500, 1000, 500), kind=ImageKind.PICTURE)}]  # fmt: skip
    scene["ground_opacity_over_solids"] = 0.3
    base, bodies = scene["bodies"][0], []
    for k, (model, factor, barren, method) in enumerate(BODIES):
        barren_model = {**_model(model, 1.0, False), "model": "barren_lithology", "label": "Barren rock unit", "barren": True, "rank": 1 if barren else 2}  # fmt: skip
        leading = _model(model, factor, barren)
        quantity = QUANTITIES[method]
        deposit = {
            "run": "hypotheses", "target": f"mag B{k}", "body": f"B{k}", "area": None,
            "rank": k + 1, "ranked": len(BODIES), "method": method, "model": "mag: model",
            "fill": color_ramps.body_fill(quantity), "model_colour": model_colour(model),
            "level": 0.01, "unit": "SI", "level_basis": "P90", "cells": 10, "cell_m": 25.0,
            "volume_m3": 1.0e6, "depth_from_m": 50.0, "depth_to_m": 190.0,
            "evidence": evidence_band(factor, barren), "glow": glow_band(factor),
            "barren_first": barren,
            "leading": leading, "top": barren_model if barren else leading,
            "barren_weight": 0.68 if barren else 0.25, "models": [leading, barren_model],
        }  # fmt: skip
        points, faces = _sphere((FIRST + SPACING * k, 0.0, DEPTH), RADIUS)
        bodies.append({
            **{key: value for key, value in base.items() if key not in ("vertices", "faces")},
            "name": f"B{k}", "node_id": f"deposit:{k}", "quantity": "deposit_body",
            "level_kind": "absolute", "colour": list(body_fill(quantity)),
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
  showGround=showFloor=false;camera.orient(0,0);camera.frame([0-O[0],0-O[1],(__DEPTH__-O[2])*vexag],1000);
  result.opened=S.bodies.map((_,i)=>visible[i]);result.opacity=S.bodies.map((_,i)=>bodyOpacity(i));
  // Colour bodies by deposit model opens on; the quantities' fills are read with it off.
  const tick=document.getElementById('by-model');result.byModelOn=!!tick&&tick.checked;tick.checked=false;tick.dispatchEvent(new Event('change'));
  result.ticks=[...document.querySelectorAll('#layers-deposits input[data-i]')].map(t=>t.checked);
  // How much each body's halo brightens a ring of the screen just outside its silhouette, per
  // channel (the picture with the bodies shown less the picture with them hidden), and the
  // body's colour at its centre and near its silhouette.
  const read=()=>{draw();const data=new Uint8Array(canvas.width*canvas.height*4);canvas.getContext('webgl2').readPixels(0,0,canvas.width,canvas.height,WebGL2RenderingContext.RGBA,WebGL2RenderingContext.UNSIGNED_BYTE,data);
   const at=(x,y)=>{const i=4*((canvas.height-1-Math.round(y))*canvas.width+Math.round(x));return [data[i],data[i+1],data[i+2]];};
   const mean=(points)=>[0,1,2].map(c=>points.reduce((s,p)=>s+p[c],0)/points.length);
   const around=(c,r)=>mean([...Array(12).keys()].map(k=>{const a=k*Math.PI/6;return at(c.x+r*Math.cos(a),c.y+r*Math.sin(a));}));
   return S.bodies.map((_,i)=>{const x=__FIRST__+__SPACING__*i,c=project(x,0,__DEPTH__),edge=project(x+__RADIUS__,0,__DEPTH__),r=Math.hypot(edge.x-c.x,edge.y-c.y);
    return {r,ring:around(c,r+5),far:around(c,r+11),centre:mean([at(c.x,c.y),around(c,0.25*r)]),rim:around(c,0.93*r),lit:[at(c.x+0.42*r,c.y-0.42*r),at(c.x-0.42*r,c.y+0.42*r)]};});};
  const shown=read();S.bodies.forEach((_,i)=>{visible[i]=false;});const hidden=read();S.bodies.forEach((_,i)=>{visible[i]=true;});
  result.ring=shown.map((s,i)=>s.ring.map((v,c)=>v-hidden[i].ring[c]));result.centre=shown.map(s=>s.centre);result.behind=hidden.map(s=>s.centre);result.rim=shown.map(s=>s.rim);result.lit=shown.map(s=>s.lit);
  updateLegend();result.legend=document.getElementById('legend-layers').textContent;
  result.swatches=[...document.querySelectorAll('#legend-layers .sw')].map(s=>[s.className,s.style.getPropertyValue('--glow')]);
  draw();result.labelDots=[...document.querySelectorAll('#labels .deposit')].map(l=>l.style.getPropertyValue('--swatch'));
  result.treeDots=[...document.querySelectorAll('#layers-deposits .sw')].map(s=>[s.className,s.style.background]);
  // Colour bodies by deposit model, under Display.
  tick.checked=true;tick.dispatchEvent(new Event('change'));
  result.byModel=read().map(s=>s.centre);result.legendByModel=document.getElementById('legend-layers').textContent;
  result.labelDotsByModel=[...document.querySelectorAll('#labels .deposit')].map(l=>l.style.getPropertyValue('--swatch'));
  tick.checked=false;tick.dispatchEvent(new Event('change'));result.back=read().map(s=>s.centre);
  // The strong body's halo, 5 and 11 pixels out, small on the screen and drawn in until it is
  // about three times as large.
  const halo=(extent)=>{camera.frame([__FIRST__+__SPACING__-O[0],0-O[1],(__DEPTH__-O[2])*vexag],extent);
   const on=read()[1];visible[1]=false;const off=read()[1];visible[1]=true;
   return {r:on.r,ring:on.ring.map((v,c)=>v-off.ring[c]),far:on.far.map((v,c)=>v-off.far[c])};};
  result.small=halo(1000);result.large=halo(330);
  // The strong body see-through, at the opacity the slider sets, and drawn as a ghost while the
  // gold body is isolated: its halo, 5 pixels out, against the picture without it.
  const opacity=document.getElementById('body-alpha');opacity.value='0.4';opacity.dispatchEvent(new Event('input'));
  result.seeOpacity=bodyOpacity(1);result.see=halo(1000);
  opacity.value='1';opacity.dispatchEvent(new Event('input'));
  isolate('body',6);result.ghost=halo(1000);showAll();
  result.glError=canvas.getContext('webgl2').getError();
 }catch(e){result.error=String(e&&e.stack||e);}
 done();};
 wait();
},300));
"""
for name, value in (("DEPTH", DEPTH), ("RADIUS", RADIUS), ("FIRST", FIRST), ("SPACING", SPACING)):
    GLOW = GLOW.replace(f"__{name}__", str(value))


def _ratios(colour) -> tuple[float, float]:
    red, green, blue = colour
    return green / red, blue / red


def test_every_body_glows_one_white_by_its_evidence_in_its_quantitys_colour(tmp_path):
    browser = require_browser("the deposit bodies' glow")
    page = before_first_draw(render_scene_html(_scene()), GLOW)
    result = browser_result(browser, tmp_path, page, "glow", window="1400,800", budget_ms=6000)
    assert "error" not in result, result
    assert result["glError"] == 0
    assert all(result["opened"]) and result["ticks"] == [True] * len(BODIES), result
    # Every body opens solid, whether it glows or not and whatever its run ranks first (the
    # owner's request of 9 December 2026, where one that did not glow was see-through).
    assert result["opacity"] == [1] * len(BODIES)
    ring = np.array(result["ring"])
    very_strong, strong, positive, weak, barren_glowing, barren_matte, gold = ring.sum(axis=1)
    # The halo: brightest for very strong evidence, then strong, then positive; none below 3; a
    # body barren ground leads glows by its factor alone, as much as one a deposit model leads,
    # the one below 3 not at all.
    assert very_strong > strong > positive > 30, ring
    assert abs(weak) <= 6 and abs(barren_matte) <= 6, ring
    assert abs(barren_glowing - positive) <= 0.1 * positive, ring
    # The halo is one neutral white on every body: its three channels rise alike, though the body
    # is orange (whose own glow was orange before 30 November 2026).
    for halo in ring[[0, 1, 2, 4, 6]]:
        assert halo.min() > 0.8 * halo.max(), ring
    # The chargeable body's light yellow keeps a white halo outside it as strong as the magnetic
    # red's of the same band.
    assert gold > 0.8 * very_strong, ring
    # The body's fill is its quantity's colour where it faces the eye, seen through the ground's
    # 30 %, whatever deposit model leads it: the magnetic bodies' red (green and blue each about
    # half its red), as bright whatever its band, and the chargeable body's yellow (red and green
    # over blue).
    centre, rim = np.array(result["centre"]), np.array(result["rim"])
    green, blue = _ratios(color_ramps.hex_to_rgb(color_ramps.BODY_FILL_COLOURS["magnetic"]))
    for k in (0, 1, 2):
        r, g, b = centre[k]
        assert r > b and r > g and abs(g / r - green) < 0.12, (k, centre[k])
        assert abs(b / r - blue) < 0.15, (k, centre[k])
    assert np.ptp(centre[[0, 1, 2], 0]) < 8, centre
    # A body barren ground leads is filled as fully as one a deposit model leads in its band, up
    # to the light's turn across the screen (a faint body, at 30 %, showed the grey ground through
    # it and lay 40 or more from it).
    assert np.abs(centre[4] - centre[2]).max() < 16, centre
    assert np.abs(centre[5] - centre[3]).max() < 16, centre
    assert centre[6][2] < 0.85 * min(centre[6][0], centre[6][1]), centre[6]
    # A glowing body is lit as every solid is, so its shape reads: halfway out toward the key
    # light (the viewer's upper right) it is brighter, over its three channels, than halfway out
    # on the other side. The white toward its silhouette, the more the stronger its evidence,
    # evens the two sides a little: the very strong body leads by 9, the strong one by 18.
    lit = np.array(result["lit"], float)
    for k in (0, 1, 2, 6):
        toward_key, away = lit[k]
        assert toward_key.sum() > away.sum() + 5, (k, lit[k])

    # Toward its silhouette a glowing body turns whiter, the more so the stronger its evidence: its
    # saturation falls; a body below 3 turns no whiter.
    whiter = saturation(centre) - saturation(rim)
    assert whiter[0] > whiter[1] > whiter[2] > 0.07, (whiter, centre, rim)
    assert whiter[3] < 0.03 and whiter[5] < 0.03, whiter
    # The deposit model is the dot on each body's label and in the layer tree, in its colour.
    models = {"rgb(245,141,88)", "rgb(244,174,30)"}
    dots = {dot.replace(" ", "") for dot in result["labelDots"]}
    assert len(result["labelDots"]) >= 4 and dots <= models, result["labelDots"]
    assert all("dot" in kind.split() for kind, _ in result["treeDots"]), result["treeDots"]
    assert {background.replace(" ", "") for _, background in result["treeDots"]} == models
    # Colour bodies by deposit model is on when the page opens; on, it fills the bodies in their
    # models' colours (the porphyry's copper, its green about 0.58 of its red and its blue about
    # 0.36) and the legend names the deposit types as the fill; off, the quantities' colours come
    # back. The labels' dots keep the models' colours throughout.
    assert result["byModelOn"], result
    by_model = np.array(result["byModel"])
    green, blue = _ratios(
        color_ramps.hex_to_rgb(color_ramps.DEPOSIT_MODEL_COLOURS["porphyry_cu_mo"])
    )
    for k in (0, 1, 2):
        r, g, b = by_model[k]
        assert r > g > b and abs(g / r - green) < 0.12 and abs(b / r - blue) < 0.15, by_model[k]
    assert "Deposit type (colour)" in result["legendByModel"], result["legendByModel"]
    assert "Measured quantity (fill)" not in result["legendByModel"], result["legendByModel"]
    assert result["labelDotsByModel"] == result["labelDots"]
    assert np.abs(np.array(result["back"]) - centre).max() <= 2, (result["back"], centre)
    # The legend: what was measured, the deposit types, the white glow by band and the bodies
    # barren ground leads.
    for words in (
        "Deposit-hypothesis bodies (7)",
        "Measured quantity (fill)",
        "Magnetic susceptibility or magnetisation (6)",
        "Chargeability (1)",
        "Deposit type (dot on the label)",
        "Porphyry Cu-Mo(-Au) stockwork (6)",
        "Intrusion-related gold (reduced) (1)",
        "Evidence (white glow)",
        "very strong, a Bayes factor above 150: brightest glow (2)",
        "positive, a Bayes factor of 3 to 20: faint glow (2)",
        "below 3: no glow (2)",
        "Kass and Raftery, 1995",
        "Barren ground ranked first",
        "Barren ground ranked first, drawn as the rest: 2, 1 of them glowing",
    ):
        assert words in result["legend"], (words, result["legend"])
    # The halo is a broad band whatever the body's size on the screen: drawn in until the body is
    # about three times as large, its strong body's halo is as bright 5 and 11 pixels out as when
    # it was small (a halo faded by the cosine to the eye grew faint round a body large on the
    # screen, whose ring lies where that cosine is small), and 11 pixels out still adds a good
    # share of its white.
    small, large = result["small"], result["large"]
    assert large["r"] > 2.5 * small["r"], (small, large)
    for at in ("ring", "far"):
        assert sum(large[at]) > 0.8 * sum(small[at]), (at, small, large)
    assert sum(small["far"]) > 0.25 * sum(small["ring"]) > 60, small
    # See-through at the slider's 40 %, the strong body keeps its halo outside it, if fainter
    # where the bodies behind and the ground show through; drawn as a ghost it has none.
    assert result["seeOpacity"] == 0.4, result
    assert sum(result["see"]["ring"]) > 0.4 * sum(small["ring"]) > 30, (result["see"], small)
    assert abs(sum(result["ghost"]["ring"])) <= 6, result["ghost"]
    glows = [glow for kind, glow in result["swatches"] if "glow" in kind.split()]
    assert glows and all(glow.startswith("rgba(255, 255, 255,") or glow.startswith("rgba(255,255,255,") for glow in glows), result["swatches"]  # fmt: skip
    assert "faint" not in result["legend"].replace("faint glow", ""), result["legend"]


def test_the_bodies_their_legend_and_details_read_in_mongolian(tmp_path):
    """Every word the page shows of the bodies, whatever their run ranks first, their legend's
    three groups, their labels and their details has its Mongolian; only the data names stay as
    recorded."""

    from tests.test_scene_language import _mongolian

    scene = _scene()
    page = tmp_path / "glow.html"
    page.write_text(render_scene_html(scene), encoding="utf-8")
    # The fixture's own names: its project, run, ground image, model and bodies.
    data = {
        scene["project"],
        scene["run_id"],
        scene["status"],
        "Ground",
        "hypotheses",
        "mag: model",
    }
    data |= {f"B{k}" for k in range(len(BODIES))}
    result = _mongolian(tmp_path, page, data)
    assert "error" not in result, result
    assert result["leftovers"] == [], result["leftovers"]


def test_a_bodys_faces_turn_out_by_its_own_centre_however_far_from_the_origin(tmp_path):
    """Which way a body's faces turn, which a glowing body's halo is pushed out by, is found from
    the volume they enclose about the body's own centre (SceneShading.outwardSign, under either
    engine): a sphere with a cap of faces missing, as a deposit body cut open at the terrain may
    be, at coordinates as recorded (metres from the projection's origin, millions away) turns the
    way the closed sphere turns, and the other way when its faces are wound the other way. Measured
    about the origin, the missing cap's cone outweighed the sphere and turned it inside out."""

    node = require_node("which way a body's faces turn")
    points, faces = _sphere((0.0, 0.0, 0.0), 100.0)
    centres = points[faces].mean(axis=1)
    open_ = faces[centres[:, 1] < 85.0]
    far = points + (684_991.7, 5_452_024.8, 894.3)
    shapes = {
        "closed": (points, faces),
        "open far": (far, open_),
        "open far turned": (far, open_[:, ::-1]),
    }
    encoded = {name: [p.ravel().tolist(), f.ravel().tolist()] for name, (p, f) in shapes.items()}
    checks = f"""
const shapes={json.dumps(encoded)};
console.log(JSON.stringify(Object.fromEntries(Object.entries(shapes).map(([name,[p,f]])=>[name,SceneShading.outwardSign(p,f)]))));
"""
    result = run_product_script(node, tmp_path, "viewer/scene_shading.js", checks)
    signs = json.loads(result.stdout.strip().splitlines()[-1])
    assert len(open_) < len(faces), "the cap is missing"
    assert signs["closed"] in (1, -1), signs
    assert signs["open far"] == signs["closed"], signs
    assert signs["open far turned"] == -signs["closed"], signs
