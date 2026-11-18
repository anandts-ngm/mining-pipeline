"""Depth fog and body outlines in the 3-D view: fog off leaves every pixel as it was and fog on
tints nothing nearer than the point the view turns about; outlines draw a cube's edges and only a
sphere's rim, never across its smooth faces."""

from __future__ import annotations

import json

import numpy as np

from mining_pipeline.core.datasets.scientific_scene import encode_display_surface
from mining_pipeline.products.scene_browser import render_scene_html
from mining_pipeline.products.scene_compose import textured_mesh
from tests.helpers.browser import (
    FIRST_DRAW,
    browser_result,
    require_browser,
    require_node,
    run_product_script,
)
from tests.helpers.scenes import _scene


def _cube(centre, half):
    corners = np.array([[x, y, z] for z in (-1, 1) for y in (-1, 1) for x in (-1, 1)], float)
    faces = [[0, 2, 1], [1, 2, 3], [4, 5, 6], [5, 7, 6], [0, 1, 4], [1, 5, 4],
             [2, 6, 3], [3, 6, 7], [0, 4, 2], [2, 4, 6], [1, 3, 5], [3, 7, 5]]  # fmt: skip
    return np.asarray(centre) + half * corners, np.array(faces)


def _sphere(centre, radius, rings=24, segments=48):
    """A closed sphere whose triangles share every vertex, poles and seam included, so no edge
    is a boundary and neighbouring triangles turn by 7.5 degrees."""

    points = [[0.0, 0.0, radius]]
    for ring in range(1, rings):
        theta = np.pi * ring / rings
        for segment in range(segments):
            phi = 2 * np.pi * segment / segments
            points.append(
                [
                    radius * np.sin(theta) * np.cos(phi),
                    radius * np.sin(theta) * np.sin(phi),
                    radius * np.cos(theta),
                ]
            )
    points.append([0.0, 0.0, -radius])
    at = lambda ring, segment: 1 + (ring - 1) * segments + segment % segments  # noqa: E731
    south = len(points) - 1
    faces = [[0, at(1, s), at(1, s + 1)] for s in range(segments)]
    for ring in range(1, rings - 1):
        for s in range(segments):
            faces += [
                [at(ring, s), at(ring + 1, s), at(ring + 1, s + 1)],
                [at(ring, s), at(ring + 1, s + 1), at(ring, s + 1)],
            ]
    faces += [[south, at(rings - 1, s + 1), at(rings - 1, s)] for s in range(segments)]
    return np.asarray(centre) + np.array(points), np.array(faces)


def test_feature_edges_hold_a_cubes_creases_and_a_squares_rim_but_no_sphere_crease(tmp_path):
    node = require_node("feature edges")
    shapes = {
        "cube": _cube((0, 0, 0), 1.0),
        "sphere": _sphere((0, 0, 0), 1.0),
        "square": (
            np.array([[0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0]], float),
            np.array([[0, 1, 2], [0, 2, 3]]),
        ),
    }
    checks = f"""
const shapes={json.dumps({name: [points.ravel().tolist(), faces.ravel().tolist()] for name, (points, faces) in shapes.items()})};
const counts={{}};
for(const [name,[points,faces]] of Object.entries(shapes)){{const lines=SceneShading.featureEdges(points,faces);
 let always=0,edges=lines.length/20;for(let k=0;k<edges;k++)always+=lines[k*20+9];counts[name]=[edges,always];}}
console.log(JSON.stringify(counts));
"""
    result = run_product_script(node, tmp_path, "viewer/scene_shading.js", checks)
    counts = json.loads(result.stdout.strip().splitlines()[-1])
    # A cube's 12 edges meet at 90 degrees; its 6 face diagonals join coplanar triangles.
    assert counts["cube"] == [18, 12]
    # Every edge of the closed sphere joins two triangles at 7.5 degrees, so it has 3/2 as many
    # edges as triangles and none is always drawn.
    assert counts["sphere"] == [3 * len(shapes["sphere"][1]) // 2, 0]
    # An open square's four sides each hold one triangle; its diagonal is flat.
    assert counts["square"] == [5, 4]


def _render(tmp_path, scene, script, name):
    browser = require_browser("depth fog and outlines")
    checks = r"""
window.addEventListener('load',()=>setTimeout(()=>{
 const result={};
 try {
  showGround=showFloor=false;
  const pixels=()=>{draw();const data=new Uint8Array(canvas.width*canvas.height*4);gl.readPixels(0,0,canvas.width,canvas.height,gl.RGBA,gl.UNSIGNED_BYTE,data);return data;};
  const at=(data,[e,n,z])=>{const p=project(e,n,z),i=4*((canvas.height-1-Math.round(p.y))*canvas.width+Math.round(p.x));return [data[i],data[i+1],data[i+2]];};
  __SCRIPT__
  result.glError=gl.getError();
 }catch(e){result.error=String(e&&e.stack||e);}
 const out=document.createElement('pre');out.id='__NAME__';out.textContent=JSON.stringify(result);document.body.append(out);
},300));
""".replace("__SCRIPT__", script).replace("__NAME__", name)
    page = render_scene_html(scene).replace(FIRST_DRAW, checks + FIRST_DRAW)
    result = browser_result(browser, tmp_path, page, name)
    assert "error" not in result and result["glError"] == 0, result
    return result


def test_fog_off_leaves_every_pixel_and_tints_nothing_nearer_than_the_pivot(tmp_path):
    """Looking straight down at the point the view turns about (560 m below the camera): a
    section 200 m above that point keeps its image's colour with fog on, a body 400 m below it
    fades toward the background, and switching fog off again gives back every pixel."""

    scene = _scene()
    scene["drillholes"], scene["geology"] = [], []
    rgba = np.zeros((2, 2, 4), dtype=np.uint8)
    rgba[...] = (200, 60, 30, 255)
    square = np.array([[-40, -40, 0], [40, -40, 0], [40, 40, 0], [-40, 40, 0]], float)
    near, far = (-90.0, 0.0, 200.0), (150.0, 0.0, -400.0)
    scene["textured"] = [textured_mesh("Near section", "Sections", square + near, [[0, 1, 2], [0, 2, 3]],
                                       np.array([[0, 0], [1, 0], [1, 1], [0, 1]]), rgba, legend={}, visible=True, nearest=True)]  # fmt: skip
    scene["bodies"][0].update(encode_display_surface(*_cube(far, 60.0)))
    scene["bodies"][0]["colour"] = [0.85, 0.13, 0.13]
    script = """
  camera.orient(0,0);
  const off=pixels();showFog=true;const on=pixels();showFog=false;const again=pixels();
  result.unchanged=off.every((v,i)=>v===again[i]);
  result.near=[at(off,__NEAR__),at(on,__NEAR__)];result.far=[at(off,__FAR__),at(on,__FAR__)];
""".replace("__NEAR__", json.dumps(near)).replace(
        "__FAR__", json.dumps([far[0], far[1], far[2] + 60.0])
    )
    result = _render(tmp_path, scene, script, "fog-result")
    assert result["unchanged"] is True
    assert result["near"] == [[200, 60, 30], [200, 60, 30]], result
    (red, green, blue), (fogged_red, fogged_green, fogged_blue) = result["far"]
    # The far body's top fades toward the background (15, 20, 26): its red falls, by a share.
    assert red > 150 and 40 < red - fogged_red < 0.6 * (red - 15), result


def test_outlines_draw_a_cubes_edges_and_only_a_spheres_rim(tmp_path):
    scene = _scene()
    scene["drillholes"], scene["geology"] = [], []
    base = scene["bodies"][0]
    cube, sphere = (-90.0, 0.0, 0.0), (90.0, 0.0, 0.0)
    scene["bodies"] = [
        {
            **base,
            "name": "Cube",
            "colour": [0.85, 0.13, 0.13],
            **encode_display_surface(*_cube(cube, 40.0)),
        },
        {
            **base,
            "name": "Sphere",
            "colour": [0.85, 0.13, 0.13],
            **encode_display_surface(*_sphere(sphere, 55.0)),
        },
    ]
    corners = _cube(cube, 40.0)[0]
    edges = [
        (a, b)
        for a in range(8)
        for b in range(a + 1, 8)
        if np.count_nonzero(corners[a] != corners[b]) == 1
    ]
    middles = [((corners[a] + corners[b]) / 2).tolist() for a, b in edges]
    script = """
  const off=pixels();showOutlines=true;const on=pixels();
  const changed=(x,y)=>{const i=4*((canvas.height-1-y)*canvas.width+x);return Math.abs(off[i]-on[i])+Math.abs(off[i+1]-on[i+1])+Math.abs(off[i+2]-on[i+2])>30;};
  const near=p=>{for(let dy=-2;dy<=2;dy++)for(let dx=-2;dx<=2;dx++)if(changed(Math.round(p.x)+dx,Math.round(p.y)+dy))return true;return false;};
  result.edges=__MIDDLES__.map(m=>near(project(...m)));
  const c=project(...__SPHERE__),rim=project(__SPHERE__[0],__SPHERE__[1],__SPHERE__[2]+55),r=Math.hypot(rim.x-c.x,rim.y-c.y);
  let inside=0,ring=0;for(let y=0;y<canvas.height;y++)for(let x=0;x<canvas.width;x++){const d=Math.hypot(x-c.x,y-c.y);
   if(d<0.8*r&&changed(x,y))inside++;if(d>0.8*r&&d<1.3*r&&changed(x,y))ring++;}
  result.sphere=[inside,ring,r];
""".replace("__MIDDLES__", json.dumps(middles)).replace("__SPHERE__", json.dumps(sphere))
    result = _render(tmp_path, scene, script, "outline-result")
    assert len(result["edges"]) == 12
    # From above and to one side a cube shows nine of its twelve edges; the three behind it stay
    # hidden by its faces.
    assert sum(result["edges"]) == 9, result
    inside, ring, radius = result["sphere"]
    assert radius > 40 and inside == 0 and ring > 2 * radius, result
