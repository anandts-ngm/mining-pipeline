"""The 3-D view's light keeps the legends: a body's face lit head-on is drawn in its swatch's
colour, within a stated CIEDE2000, in a plan and a level view, by a matte light chosen for it
(scene_three.ts)."""

from __future__ import annotations

import json
import math

import numpy as np
import pytest

from mining_pipeline.core.datasets.scientific_scene import encode_display_surface
from mining_pipeline.products import color_ramps
from mining_pipeline.products.scene_browser import render_scene_html
from mining_pipeline.products.scene_compose import shell_colour
from tests.helpers.browser import (
    FIRST_DRAW,
    browser_result,
    require_browser,
    require_node,
    run_product_script,
)
from tests.helpers.scenes import _scene

#: The largest CIEDE2000 between a shell's swatch and its face lit head-on, and for a categorical
#: colour (a quantity without a palette position), and the most on average, from level to plan.
#: Measured: 1.16 at most in plan and 1.08 level, shells and categorical colours alike, 0.75 on
#: average in plan and 0.85 level.
DELTA_E00 = {"shell": 1.3, "categorical": 1.3, "mean": 0.9}
#: The canvas's WebGL 2 context, which the checks read the canvas through.
CONTEXT = "const context=canvas.getContext('webgl2');"
#: The key light's direction in view space (scene_shading.ts), from the viewer's upper right.
KEY_LIGHT = np.array([0.4, 0.3, 0.85]) / math.hypot(0.4, 0.3, 0.85)


def legend_colours() -> dict[str, tuple[float, float, float]]:
    """Every colour a shell's swatch can take: levels across each quantity's fixed scale and the
    chargeable classes (a shell's certain core and widest extent take its own), the coincidence
    colour, the deposit models' and the categorical palette."""

    colours = {}
    for quantity, scale in color_ramps.SHELL_SCALES.items():
        for level in np.geomspace(scale.minimum, scale.maximum, 9):
            colours[f"{quantity} {level:.3g}"] = tuple(shell_colour(quantity, level))
    for quantity in color_ramps.SHELL_CLASS_POSITIONS:
        colours[quantity] = tuple(shell_colour(quantity))
    colours["coincidence"] = tuple(color_ramps.hex_to_rgb(color_ramps.COINCIDENCE_COLOUR))
    # A deposit-hypothesis body is lit as a shell is, whether it glows or not; its glow whitens it
    # only toward its silhouette.
    for model, colour in color_ramps.DEPOSIT_MODEL_COLOURS.items():
        colours[f"categorical deposit {model}"] = tuple(color_ramps.hex_to_rgb(colour))
    for index, colour in enumerate(color_ramps.categorical_colours(10)):
        colours[f"categorical {index}"] = tuple(color_ramps.hex_to_rgb(colour))
    return colours


def _quad(centre, normal, half=15.0):
    """A square facing ``normal`` (world), wound either way: the page lights both sides."""

    across = np.cross(normal, [0.0, 0.0, 1.0] if abs(normal[2]) < 0.9 else [1.0, 0.0, 0.0])
    across /= np.linalg.norm(across)
    along = np.cross(normal, across)
    corners = [
        np.asarray(centre) + half * (a * across + b * along)
        for a, b in ((-1, -1), (1, -1), (1, 1), (-1, 1))
    ]
    return np.array(corners), np.array([[0, 1, 2], [0, 2, 3]])


@pytest.mark.parametrize("view", ["plan", "level"])
def test_a_body_lit_head_on_shows_its_legend_colour(tmp_path, view):
    skimage_color = pytest.importorskip("skimage.color")
    browser = require_browser("the light keeps the legends")
    colours = legend_colours()
    scene = _scene()
    scene["drillholes"], scene["geology"] = [], []
    # The view turns the world into view space: in plan view (yaw 0, pitch 0) not at all; in a
    # level view looking north, a world normal (x, -z, y) faces view-space (x, y, z). Each quad
    # faces the key light in the view it is measured in. Each is small enough (16 m across, 42 m
    # apart) that none stands within the ambient occlusion's reach of another, which would darken
    # it by design; this measures the light alone.
    light = KEY_LIGHT if view == "plan" else np.array([KEY_LIGHT[0], -KEY_LIGHT[2], KEY_LIGHT[1]])
    base, bodies, centres = scene["bodies"][0], [], []
    for k, (name, colour) in enumerate(colours.items()):
        column, row = k % 9, k // 9
        across, up = -168.0 + 42.0 * column, 126.0 - 42.0 * row
        centre = (across, up, 0.0) if view == "plan" else (across, 0.0, up)
        centres.append(centre)
        bodies.append({**base, "name": name, "quantity": None, "level": None, "colour": list(colour),
                       **encode_display_surface(*_quad(centre, light, half=8.0))})  # fmt: skip
    scene["bodies"] = bodies
    pitch = 0 if view == "plan" else 1.5707
    checks = r"""
window.addEventListener('load',()=>setTimeout(()=>{
 const result={};
 try {
  showGround=showFloor=false;camera.orient(0,__PITCH__);draw();__CONTEXT__
  const data=new Uint8Array(canvas.width*canvas.height*4);context.readPixels(0,0,canvas.width,canvas.height,context.RGBA,context.UNSIGNED_BYTE,data);
  result.pixels=__CENTRES__.map(([e,n,z])=>{const p=project(e,n,z),x=Math.round(p.x),y=canvas.height-1-Math.round(p.y),i=4*(y*canvas.width+x);return [data[i],data[i+1],data[i+2]];});
  result.glError=context.getError();
 }catch(e){result.error=String(e);}
 const out=document.createElement('pre');out.id='light-result';out.textContent=JSON.stringify(result);document.body.append(out);
},100));
""".replace("__PITCH__", str(pitch)).replace("__CENTRES__", json.dumps(centres))
    checks = checks.replace("__CONTEXT__", CONTEXT)
    page = render_scene_html(scene).replace(FIRST_DRAW, checks + FIRST_DRAW)
    path = tmp_path / "light.html"
    result = browser_result(
        browser, tmp_path, page, "light-result", window="900,700", path=path, url=path.as_uri()
    )
    assert "error" not in result and result["glError"] == 0, result
    swatches = np.array([[round(v * 255) for v in colour] for colour in colours.values()]) / 255
    drawn = np.array(result["pixels"]) / 255
    errors = skimage_color.deltaE_ciede2000(
        skimage_color.rgb2lab(swatches), skimage_color.rgb2lab(drawn)
    )
    report = {name: round(float(error), 2) for name, error in zip(colours, errors, strict=True)}
    shells = [error for name, error in report.items() if not name.startswith("categorical")]
    limits = DELTA_E00
    assert max(shells) <= limits["shell"], report
    assert max(report.values()) <= limits["categorical"], report
    assert np.mean(list(report.values())) < limits["mean"], report


#: The most a channel of a body's face lit head-on may change, out of 255, when the haze and the
#: sky are switched on while the body lies at the point the camera turns about (well within
#: HAZE_FROM times its distance): none, but for rounding.
HAZE_NEAR_MOST = 1


def test_the_haze_leaves_a_near_body_s_colour_and_fades_only_a_far_one(tmp_path):
    """With Haze and sky on (as the page opens), a body's face lit head-on at the point the camera
    turns about keeps its colour to the pixel, flat-lit, in plan; seen from far beyond, from a
    camera turning about a point high above it, the same face fades toward the horizon."""

    browser = require_browser("the haze keeps near colours")
    scene = _scene()
    scene["drillholes"], scene["geology"] = [], []
    base, bodies, centres = scene["bodies"][0], [], []
    for k, colour in enumerate(list(legend_colours().values())[:9]):
        centre = (-168.0 + 42.0 * k, 0.0, 0.0)
        centres.append(centre)
        bodies.append({**base, "name": f"face {k}", "quantity": None, "level": None, "colour": list(colour),
                       **encode_display_surface(*_quad(centre, KEY_LIGHT, half=8.0))})  # fmt: skip
    scene["bodies"] = bodies
    checks = r"""
window.addEventListener('load',()=>setTimeout(()=>{
 const result={};
 try {
  showGround=showFloor=false;camera.orient(0,0);__CONTEXT__
  const read=haze=>{appearance.haze=haze;draw();const data=new Uint8Array(canvas.width*canvas.height*4);context.readPixels(0,0,canvas.width,canvas.height,context.RGBA,context.UNSIGNED_BYTE,data);
   return __CENTRES__.map(([e,n,z])=>{const p=project(e,n,z),x=Math.round(p.x),y=canvas.height-1-Math.round(p.y),i=4*(y*canvas.width+x);return [data[i],data[i+1],data[i+2]];});};
  camera.frame([0-O[0],0-O[1],(0-O[2])*vexag],500);result.near=[read(true),read(false)];
  camera.frame([0-O[0],0-O[1],(4000-O[2])*vexag],400);result.far=[read(true),read(false)];
  result.glError=context.getError();
 }catch(e){result.error=String(e);}
 const out=document.createElement('pre');out.id='haze-result';out.textContent=JSON.stringify(result);document.body.append(out);
},100));
""".replace("__CENTRES__", json.dumps(centres)).replace("__CONTEXT__", CONTEXT)
    page = render_scene_html(scene).replace(FIRST_DRAW, checks + FIRST_DRAW)
    path = tmp_path / "haze.html"
    result = browser_result(
        browser, tmp_path, page, "haze-result", window="900,700", path=path, url=path.as_uri()
    )
    assert "error" not in result and result["glError"] == 0, result
    hazed, clear = (np.array(pixels, float) for pixels in result["near"])
    assert np.abs(hazed - clear).max() <= HAZE_NEAR_MOST, result
    hazed, clear = (np.array(pixels, float) for pixels in result["far"])
    assert np.abs(hazed - clear).mean() >= 8, result


def test_a_section_stays_unlit_in_its_images_colours(tmp_path):
    """A textured mesh (a section, sample markers) takes none of the shaded light: tilted any way,
    each pixel is its image's colour."""

    from mining_pipeline.products.scene_compose import textured_mesh

    browser = require_browser("sections stay unlit")
    scene = _scene()
    scene["drillholes"], scene["geology"], scene["bodies"] = [], [], []
    rgba = np.zeros((2, 2, 4), dtype=np.uint8)
    rgba[...] = (200, 60, 30, 255)
    centres = [(-80.0, 0.0, 0.0), (80.0, 0.0, 0.0)]
    uv = np.array([[0, 0], [1, 0], [1, 1], [0, 1]])
    scene["textured"] = []
    for k, (centre, normal) in enumerate(
        zip(centres, (KEY_LIGHT, np.array([0.0, -0.8, 0.6])), strict=True)
    ):
        points, faces = _quad(centre, normal, half=40.0)
        scene["textured"].append(
            textured_mesh(
                f"Section {k}",
                "Sections",
                points,
                faces,
                uv,
                rgba,
                legend={},
                visible=True,
                nearest=True,
            )
        )
    checks = r"""
window.addEventListener('load',()=>setTimeout(async()=>{
 const result={};
 try {
  showGround=showFloor=false;camera.orient(0,0);__CONTEXT__
  // scene_three reads the sections' pictures itself: drawn once nothing is in flight.
  for(let k=0;k<100;k++){draw();if(three.pending()===0)break;await new Promise(r=>setTimeout(r,50));}
  const data=new Uint8Array(canvas.width*canvas.height*4);context.readPixels(0,0,canvas.width,canvas.height,context.RGBA,context.UNSIGNED_BYTE,data);
  result.pixels=__CENTRES__.map(([e,n,z])=>{const p=project(e,n,z),i=4*((canvas.height-1-Math.round(p.y))*canvas.width+Math.round(p.x));return [data[i],data[i+1],data[i+2]];});
 }catch(e){result.error=String(e);}
 const out=document.createElement('pre');out.id='unlit-result';out.textContent=JSON.stringify(result);document.body.append(out);
},300));
""".replace("__CENTRES__", json.dumps(centres)).replace("__CONTEXT__", CONTEXT)
    page = render_scene_html(scene).replace(FIRST_DRAW, checks + FIRST_DRAW)
    result = browser_result(browser, tmp_path, page, "unlit-result")
    assert "error" not in result, result
    assert result["pixels"] == [[200, 60, 30], [200, 60, 30]], result


def test_a_stair_of_faces_is_shaded_as_its_slope(tmp_path):
    """A shell contoured on a model's cells is a stair of flat faces; its shading normals follow
    the slope the stair approximates, not each tread and riser."""

    node = require_node("smooth shading normals")
    # A stair rising 1 m for every 2 m across (treads drawn in two 1 m faces), 6 m deep, wound so
    # its faces look up and toward -x.
    profile = [(0.0, 0.0)]
    for _ in range(8):
        x, z = profile[-1]
        profile += [(x, z + 1), (x + 1, z + 1), (x + 2, z + 1)]
    depth = 6
    points = [(x, y, z) for x, z in profile for y in range(depth + 1)]
    at = lambda j, y: j * (depth + 1) + y  # noqa: E731
    faces = []
    for j in range(len(profile) - 1):
        for y in range(depth):
            a, b, c, d = at(j, y), at(j + 1, y), at(j + 1, y + 1), at(j, y + 1)
            faces += [[a, b, c], [a, c, d]]
    checks = f"""
const points={json.dumps(np.ravel(points).tolist())},faces={json.dumps(np.ravel(faces).tolist())};
console.log(JSON.stringify([0,SceneShading.NORMAL_PASSES].map(passes=>Array.from(SceneShading.smoothNormals(points,faces,passes)))));
"""
    result = run_product_script(node, tmp_path, "viewer/scene_shading.js", checks)
    raw, smoothed = (
        np.reshape(n, (-1, 3)) for n in json.loads(result.stdout.strip().splitlines()[-1])
    )
    slope = np.array([-1.0, 0.0, 2.0]) / math.sqrt(5)
    inner = [at(j, y) for j in range(4, len(profile) - 4) for y in range(2, depth - 1)]

    def off_slope(normals):
        return np.degrees(np.arccos(np.clip(normals[inner] @ slope, -1, 1))).max()

    # A vertex in the middle of a tread takes the tread's normal alone, 27 degrees off the slope;
    # smoothed over its neighbours every vertex lies within 10 degrees of it.
    assert off_slope(raw) > 20
    assert off_slope(smoothed) < 10
    assert np.allclose(np.linalg.norm(smoothed, axis=1), 1, atol=1e-5)


def _linear(value: float) -> float:
    value /= 255
    return value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4


def test_the_light_is_matte_and_soft(tmp_path):
    """A face turned halfway between the key light and the eye, where a highlight would lie, is no
    brighter than one lit head-on, and a face turned from the key keeps a good share of its light
    instead of falling nearly black."""

    browser = require_browser("matte, soft light")
    scene = _scene()
    scene["drillholes"], scene["geology"] = [], []
    base = scene["bodies"][0]
    # In plan view the view space is the world's, the eye straight above.
    toward_eye = KEY_LIGHT + [0.0, 0.0, 1.0]
    away = np.array([-0.8, -0.6, 0.4])
    normals = {
        "head-on": KEY_LIGHT,
        "highlight": toward_eye / np.linalg.norm(toward_eye),
        "turned away": away / np.linalg.norm(away),
    }
    assert float(np.dot(normals["turned away"], KEY_LIGHT)) < 0
    centres = [(-60.0 + 60.0 * k, 0.0, 0.0) for k in range(len(normals))]
    scene["bodies"] = [
        {**base, "name": name, "quantity": None, "level": None, "colour": [0.6, 0.6, 0.6],
         **encode_display_surface(*_quad(centre, normal, half=8.0))}
        for (name, normal), centre in zip(normals.items(), centres, strict=True)
    ]  # fmt: skip
    checks = r"""
window.addEventListener('load',()=>setTimeout(()=>{
 const result={};
 try {
  showGround=showFloor=false;camera.orient(0,0);draw();__CONTEXT__
  const data=new Uint8Array(canvas.width*canvas.height*4);context.readPixels(0,0,canvas.width,canvas.height,context.RGBA,context.UNSIGNED_BYTE,data);
  result.pixels=__CENTRES__.map(([e,n,z])=>{const p=project(e,n,z),i=4*((canvas.height-1-Math.round(p.y))*canvas.width+Math.round(p.x));return data[i+1];});

 }catch(e){result.error=String(e);}
 const out=document.createElement('pre');out.id='matte-result';out.textContent=JSON.stringify(result);document.body.append(out);
},100));
""".replace("__CENTRES__", json.dumps(centres)).replace("__CONTEXT__", CONTEXT)
    page = render_scene_html(scene).replace(FIRST_DRAW, checks + FIRST_DRAW)
    path = tmp_path / "matte.html"
    result = browser_result(browser, tmp_path, page, "matte-result", path=path, url=path.as_uri())
    assert "error" not in result, result
    head_on, highlight, turned_away = (_linear(value) for value in result["pixels"])
    # A highlight of any strength would lift the face between the key and the eye above the face
    # square to the key; without one it gets a little less of the key's light.
    assert highlight <= head_on, result
    # The face turned from the key is lit by the sky and ground alone: 0.46 of the head-on face's
    # light under the hemisphere light (0.47 against the head-on face's 1.03).
    assert turned_away >= 0.3 * head_on, result
