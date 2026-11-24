"""The 3-D view's light keeps the legends: a body's face lit head-on is drawn in its swatch's
colour, within a stated CIEDE2000, in a plan and a level view."""

from __future__ import annotations

import json
import math

import numpy as np
import pytest

from mining_pipeline.core.datasets.scientific_scene import encode_display_surface
from mining_pipeline.products import color_ramps
from mining_pipeline.products.scene_browser import render_scene_html
from mining_pipeline.products.scene_compose import SHELL_PALETTES, SHELL_POSITIONS, widest_colour
from tests.helpers.browser import FIRST_DRAW, browser_result, require_browser
from tests.helpers.scenes import _scene

#: The largest CIEDE2000 between a shell's swatch and its face lit head-on, and for a categorical
#: colour (a quantity without a palette position), as the page draws them from level to plan
#: (scene_shading.ts). Measured: shells 1.12 in plan and 1.30 level, categorical orange 1.64,
#: 0.7 on average; the light's own arithmetic gives 1.27 and 1.66, the rest is 8-bit rounding.
SHELL_DELTA_E00 = 1.4
CATEGORICAL_DELTA_E00 = 1.7
#: The key light's direction in view space (scene_shading.ts), from the viewer's upper right.
KEY_LIGHT = np.array([0.4, 0.3, 0.85]) / math.hypot(0.4, 0.3, 0.85)


def legend_colours() -> dict[str, tuple[float, float, float]]:
    """Every colour a shell's swatch can take: each quantity's palette positions, each paled for
    its widest extent, the coincidence colour, the deposit models' and the dim grey of a body
    barren ground leads, and the categorical palette."""

    colours = {}
    for quantity, (pair, levels) in SHELL_POSITIONS.items():
        palette = color_ramps.palette_of(SHELL_PALETTES.get(quantity, quantity))
        for position in (*pair, *levels):
            colour = tuple(color_ramps.sample(palette, position))
            colours[f"{quantity} {position}"] = colour
            colours[f"{quantity} {position} widest"] = widest_colour(colour)
    colours["coincidence"] = tuple(color_ramps.hex_to_rgb(color_ramps.COINCIDENCE_COLOUR))
    # A deposit-hypothesis body drawn matte (its evidence weak, or barren ground leading) is lit
    # as a shell is; one that glows is drawn unlit.
    for model, colour in color_ramps.DEPOSIT_MODEL_COLOURS.items():
        colours[f"categorical deposit {model}"] = tuple(color_ramps.hex_to_rgb(colour))
    colours["deposit barren"] = tuple(color_ramps.hex_to_rgb(color_ramps.DEPOSIT_BARREN_COLOUR))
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
    # faces the key light in the view it is measured in.
    light = KEY_LIGHT if view == "plan" else np.array([KEY_LIGHT[0], -KEY_LIGHT[2], KEY_LIGHT[1]])
    base, bodies, centres = scene["bodies"][0], [], []
    for k, (name, colour) in enumerate(colours.items()):
        column, row = k % 9, k // 9
        across, up = -168.0 + 42.0 * column, 126.0 - 42.0 * row
        centre = (across, up, 0.0) if view == "plan" else (across, 0.0, up)
        centres.append(centre)
        bodies.append({**base, "name": name, "quantity": None, "level": None, "colour": list(colour),
                       **encode_display_surface(*_quad(centre, light))})  # fmt: skip
    scene["bodies"] = bodies
    pitch = 0 if view == "plan" else 1.5707
    checks = r"""
window.addEventListener('load',()=>setTimeout(()=>{
 const result={};
 try {
  showGround=showFloor=false;camera.orient(0,__PITCH__);draw();
  const data=new Uint8Array(canvas.width*canvas.height*4);gl.readPixels(0,0,canvas.width,canvas.height,gl.RGBA,gl.UNSIGNED_BYTE,data);
  result.pixels=__CENTRES__.map(([e,n,z])=>{const p=project(e,n,z),x=Math.round(p.x),y=canvas.height-1-Math.round(p.y),i=4*(y*canvas.width+x);return [data[i],data[i+1],data[i+2]];});
  result.glError=gl.getError();
 }catch(e){result.error=String(e);}
 const out=document.createElement('pre');out.id='light-result';out.textContent=JSON.stringify(result);document.body.append(out);
},100));
""".replace("__PITCH__", str(pitch)).replace("__CENTRES__", json.dumps(centres))
    page = render_scene_html(scene).replace(FIRST_DRAW, checks + FIRST_DRAW)
    result = browser_result(browser, tmp_path, page, "light-result", window="900,700")
    assert "error" not in result and result["glError"] == 0, result
    swatches = np.array([[round(v * 255) for v in colour] for colour in colours.values()]) / 255
    drawn = np.array(result["pixels"]) / 255
    errors = skimage_color.deltaE_ciede2000(
        skimage_color.rgb2lab(swatches), skimage_color.rgb2lab(drawn)
    )
    report = {name: round(float(error), 2) for name, error in zip(colours, errors, strict=True)}
    shells = [error for name, error in report.items() if not name.startswith("categorical")]
    assert max(shells) <= SHELL_DELTA_E00, report
    assert max(report.values()) <= CATEGORICAL_DELTA_E00, report
    assert np.mean(list(report.values())) < 0.8, report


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
window.addEventListener('load',()=>setTimeout(()=>{
 const result={};
 try {
  showGround=showFloor=false;camera.orient(0,0);draw();
  const data=new Uint8Array(canvas.width*canvas.height*4);gl.readPixels(0,0,canvas.width,canvas.height,gl.RGBA,gl.UNSIGNED_BYTE,data);
  result.pixels=__CENTRES__.map(([e,n,z])=>{const p=project(e,n,z),i=4*((canvas.height-1-Math.round(p.y))*canvas.width+Math.round(p.x));return [data[i],data[i+1],data[i+2]];});
 }catch(e){result.error=String(e);}
 const out=document.createElement('pre');out.id='unlit-result';out.textContent=JSON.stringify(result);document.body.append(out);
},300));
""".replace("__CENTRES__", json.dumps(centres))
    page = render_scene_html(scene).replace(FIRST_DRAW, checks + FIRST_DRAW)
    result = browser_result(browser, tmp_path, page, "unlit-result")
    assert "error" not in result, result
    assert result["pixels"] == [[200, 60, 30], [200, 60, 30]], result
