"""The 3-D view's light keeps the legends: a body is blocks on its model's cells, lit face by
face, and the face of a cell square to the view is drawn in its swatch's colour, within a stated
CIEDE2000, its top seen from above and its side seen level, by a matte light chosen for it
(scene_three.ts)."""

from __future__ import annotations

import json
import math

import numpy as np
import pytest

from mining_pipeline.products import color_ramps
from mining_pipeline.products.scene_browser import render_scene_html
from mining_pipeline.products.scene_compose import cell_mask, shell_colour
from tests.helpers.browser import (
    FIRST_DRAW,
    browser_result,
    require_browser,
    require_node,
    run_product_script,
)
from tests.helpers.scenes import _scene

#: The largest CIEDE2000 between a swatch and the face of a cell square to the view, a cell's top
#: seen from straight above and its side seen level, and the most on average. The key light,
#: from the viewer's upper right, meets such a face at 30 degrees, so a top takes 0.98 of the
#: light a face square to the key would and a side, lit less by the sky, 0.86.
#: Measured: 0.72 at most from above and 0.44 on average; 3.73 and 3.43 level.
DELTA_E00 = {"plan": {"most": 0.9, "mean": 0.6}, "level": {"most": 4.0, "mean": 3.6}}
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


#: The side of each cell the tests draw, in metres.
CELL_M = 16.0


def _cell_body(base: dict, name: str, colour, centre) -> dict:
    """A body of one cell centred on ``centre``, in ``colour``."""

    held = np.ones((1, 1, 1), dtype=bool)
    corner = np.asarray(centre, dtype=float) - CELL_M / 2
    body = {key: value for key, value in base.items() if key not in ("vertices", "faces")}
    return {**body, "name": name, "quantity": None, "level": None, "colour": list(colour),
            "visible_default": True, "cell_mask": cell_mask(held, tuple(corner), CELL_M)}  # fmt: skip


#: Run before the first frame: for each pose (yaw, pitch and the points to read), the camera
#: turned to it, looking at the middle of the points from 400 m, and the colour drawn at each
#: point.
POSES = r"""
window.addEventListener('load',()=>setTimeout(()=>{
 const result={};
 try {
  showGround=showFloor=false;const context=canvas.getContext('webgl2');
  result.views=__POSES__.map(([yaw,pitch,points])=>{const middle=[0,1,2].map(a=>points.reduce((sum,p)=>sum+p[a],0)/points.length);
   camera.orient(yaw,pitch);camera.frame([middle[0]-O[0],middle[1]-O[1],(middle[2]-O[2])*vexag],400);draw();
   const data=new Uint8Array(canvas.width*canvas.height*4);context.readPixels(0,0,canvas.width,canvas.height,context.RGBA,context.UNSIGNED_BYTE,data);
   return points.map(([e,n,z])=>{const p=project(e,n,z),i=4*((canvas.height-1-Math.round(p.y))*canvas.width+Math.round(p.x));return [data[i],data[i+1],data[i+2]];});});
  result.glError=context.getError();
 }catch(e){result.error=String(e);}
 const out=document.createElement('pre');out.id='light-result';out.textContent=JSON.stringify(result);document.body.append(out);
},100));
"""


def _drawn(tmp_path, scene: dict, poses: list) -> list:
    browser = require_browser("the light keeps the legends")
    page = render_scene_html(scene).replace(
        FIRST_DRAW, POSES.replace("__POSES__", json.dumps(poses)) + FIRST_DRAW
    )
    path = tmp_path / "light.html"
    result = browser_result(
        browser, tmp_path, page, "light-result", window="900,700", path=path, url=path.as_uri()
    )
    assert "error" not in result and result["glError"] == 0, result
    return result["views"]


@pytest.mark.parametrize("view", ["plan", "level"])
def test_a_cells_face_square_to_the_view_shows_its_legend_colour(tmp_path, view):
    skimage_color = pytest.importorskip("skimage.color")
    colours = legend_colours()
    scene = _scene()
    scene["drillholes"], scene["geology"] = [], []
    # One cell of each colour, 42 m apart: seen from above, the middle of its top is read; seen
    # level from the south, looking north, the middle of its south side.
    centres, points = [], []
    for k in range(len(colours)):
        column, row = k % 9, k // 9
        across, up = -168.0 + 42.0 * column, 126.0 - 42.0 * row
        centre = (across, up, 0.0) if view == "plan" else (across, 0.0, up)
        centres.append(centre)
        offset = (0.0, 0.0, CELL_M / 2) if view == "plan" else (0.0, -CELL_M / 2, 0.0)
        points.append([c + o for c, o in zip(centre, offset, strict=True)])
    scene["bodies"] = [
        _cell_body(scene["bodies"][0], name, colour, centre)
        for (name, colour), centre in zip(colours.items(), centres, strict=True)
    ]
    (pixels,) = _drawn(tmp_path, scene, [[0, 0 if view == "plan" else 1.5707, points]])
    swatches = np.array([[round(v * 255) for v in colour] for colour in colours.values()]) / 255
    drawn = np.array(pixels) / 255
    errors = skimage_color.deltaE_ciede2000(
        skimage_color.rgb2lab(swatches), skimage_color.rgb2lab(drawn)
    )
    report = {name: round(float(error), 2) for name, error in zip(colours, errors, strict=True)}
    limits = DELTA_E00[view]
    assert max(report.values()) <= limits["most"], report
    assert np.mean(list(report.values())) <= limits["mean"], report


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


def test_a_bodys_corners_point_out_between_its_faces(tmp_path):
    """A body is lit face by face; the normals at its corners, which push its halo out, are the
    mean of the faces meeting there, out of the body: on a box of two cells by one by one, each
    of its eight corners points out between the three faces it joins, a unit normal leaning out
    of each, and a corner with no face points straight up."""

    node = require_node("the normals at a body's corners")
    points = [(x, y, z) for z in (0, 1) for y in (0, 1) for x in (0, 2)] + [(9.0, 9.0, 9.0)]
    quads = [
        (0, 2, 3, 1), (4, 5, 7, 6), (0, 1, 5, 4), (2, 6, 7, 3), (0, 4, 6, 2), (1, 3, 7, 5)
    ]  # fmt: skip
    faces = [index for a, b, c, d in quads for index in (a, b, c, a, c, d)]
    checks = f"""
const points={json.dumps(np.ravel(points).tolist())},faces={json.dumps(faces)};
console.log(JSON.stringify([SceneShading.outwardSign(points,faces),Array.from(SceneShading.cornerNormals(points,faces))]));
"""
    result = run_product_script(node, tmp_path, "viewer/scene_shading.js", checks)
    sign, normals = json.loads(result.stdout.strip().splitlines()[-1])
    normals = np.reshape(normals, (-1, 3))
    centre = np.array([1.0, 0.5, 0.5])
    corners = np.array(points[:8], float)
    assert sign == 1
    assert np.allclose(np.linalg.norm(normals, axis=1), 1, atol=1e-6)
    assert (np.sign(normals[:8]) == np.sign(corners - centre)).all()
    assert (np.abs(normals[:8]) > 0.2).all()
    assert normals[8].tolist() == [0.0, 0.0, 1.0]


def _linear(value: float) -> float:
    value /= 255
    return value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4


def test_the_light_is_matte(tmp_path):
    """A cell's top seen from two tilts at which the key light meets it alike is drawn alike,
    though at the first it lies square to the halfway between the key light and the eye, where a
    highlight would lie; and the side of a cell turned from the key keeps a good share of its
    light instead of falling nearly black."""

    scene = _scene()
    scene["drillholes"], scene["geology"] = [], []
    scene["bodies"] = [_cell_body(scene["bodies"][0], "grey", [0.6, 0.6, 0.6], (0.0, 0.0, 0.0))]
    # Tilted by ``pitch``, a top faces (0, sin, cos) in view space: the key light meets it alike
    # at the same angle either side of its own tilt, and the halfway between the key and the eye
    # lies at the tilt below it.
    toward_key = math.atan2(KEY_LIGHT[1], KEY_LIGHT[2])
    halfway = KEY_LIGHT + [0.0, 0.0, 1.0]
    highlight = math.atan2(halfway[1], halfway[2])
    other = 2 * toward_key - highlight
    top = [[0.0, 0.0, CELL_M / 2]]
    # Turned 0.6 east of north and tilted 0.9 from straight down, the camera sees the cell's west
    # side, which faces away from the key light.
    yaw, pitch = 0.6, 0.9
    c, s, cp, sp = math.cos(yaw), math.sin(yaw), math.cos(pitch), math.sin(pitch)
    west = np.array([-c, -cp * s, sp * s])
    assert float(np.dot(west, KEY_LIGHT)) < 0 and west[2] > 0
    views = _drawn(
        tmp_path,
        scene,
        [[0, highlight, top], [0, other, top], [0, 0, top], [yaw, pitch, [[-CELL_M / 2, 0, 0]]]],
    )
    # Each point is on the grey cell, not the slate backdrop.
    assert all(len(set(view[0])) == 1 for view in views), views
    at_highlight, at_other, from_above, turned_away = (_linear(view[0][1]) for view in views)
    # A highlight of any strength would lift the top where the eye sees it mirror the key.
    assert at_highlight == pytest.approx(at_other, abs=0.01), views
    # The side turned from the key is lit by the sky and ground alone: 0.43 of the light,
    # against the 0.98 a top takes from straight above.
    assert turned_away >= 0.3 * from_above, views
