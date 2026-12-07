"""Bodies in the 3-D view: magnetic shells in their level's colour on the susceptibility scale,
magnetisation amplitude striped, and a matte light, without a highlight, so a shell reads as a
solid and not as glazed plastic."""

from __future__ import annotations

import base64

import numpy as np

from mining_pipeline.products import color_ramps
from mining_pipeline.products.scene_browser import render_scene_html
from mining_pipeline.products.scene_compose import SHELL_PATTERNS, shell_colour
from tests.helpers.browser import FIRST_DRAW, browser_result, require_browser
from tests.helpers.scenes import _scene


def test_magnetic_shells_take_their_levels_colour_on_one_scale_hotter_inwards():
    """Both magnetic quantities draw a shell in the colour its level has on the susceptibility
    scale (the geophysics rainbow, 10^-5 to 10^-1 SI, logarithmic), brought into the solids'
    band: 0.01, 0.02 and 0.05 SI step from orange through red to crimson, so nested shells read
    hotter inwards as the highs they sit under on the field maps, each step 13 or more CIEDE2000
    from the next. Magnetisation amplitude takes the same colour at the same level and is told
    apart by its stripes; a level that names no unit is in SI."""

    from skimage.color import deltaE_ciede2000, rgb2lab

    def lab(rgb):
        return rgb2lab(np.array([[rgb]], float))[0, 0]

    levels = (0.01, 0.02, 0.05)
    susceptibility = [shell_colour("susceptibility", level, "SI") for level in levels]
    assert [shell_colour("mvi_amplitude", level, "SI") for level in levels] == susceptibility
    assert [shell_colour("susceptibility", level) for level in levels] == susceptibility
    assert [round(color_ramps.shell_scale_position("susceptibility", v), 3) for v in levels] == [
        0.75,
        0.825,
        0.925,
    ]
    hues = [color_ramps.oklch(colour)[2] for colour in susceptibility]
    assert 40 < hues[0] < 55 and 25 < hues[1] < 40 and 0 < hues[2] < 15
    greens = [colour[1] for colour in susceptibility]
    assert greens[0] > greens[1] > greens[2]
    for low, high in zip(susceptibility, susceptibility[1:], strict=False):
        assert deltaE_ciede2000(lab(low), lab(high)) > 13
    assert SHELL_PATTERNS == {"mvi_amplitude": "stripes"}


def _sphere(radius: float, rings: int = 24, segments: int = 48) -> dict[str, str]:
    """A closed sphere as the scene stores a body's surface (base64 float32 vertices and uint32
    faces): a real shell is curved, and only a curved surface turns some face to where a
    highlight would lie."""

    theta = np.linspace(0.0, np.pi, rings + 1)
    phi = np.linspace(0.0, 2 * np.pi, segments, endpoint=False)
    t, f = np.meshgrid(theta, phi, indexing="ij")
    points = np.c_[
        (radius * np.sin(t) * np.cos(f)).ravel(),
        (radius * np.sin(t) * np.sin(f)).ravel(),
        (radius * np.cos(t)).ravel() - radius,
    ].astype("<f4")
    faces = []
    for i in range(rings):
        for j in range(segments):
            a, b = i * segments + j, i * segments + (j + 1) % segments
            c, d = a + segments, b + segments
            faces += [a, c, b, b, c, d]
    return {
        "vertices": base64.b64encode(points.tobytes()).decode(),
        "faces": base64.b64encode(np.asarray(faces, "<u4").tobytes()).decode(),
    }


def test_a_striped_shell_shows_in_the_rendered_body_without_a_highlight(tmp_path):
    browser = require_browser("striped shells and the matte body")
    scene = _scene()
    scene["drillholes"] = []
    scene["geology"] = []
    scene["bodies"] = scene["bodies"][:1]
    scene["bodies"][0]["colour"] = [0.85, 0.13, 0.13]
    scene["bodies"][0].update(_sphere(90.0))
    page = render_scene_html(scene)
    checks = r"""
window.addEventListener('load',()=>setTimeout(()=>{
 const result={};
 try {
  showGround=showFloor=showDepths=false;bodyAlpha=1;
  const pixels=()=>{draw();const data=new Uint8Array(canvas.width*canvas.height*4);canvas.getContext('webgl2').readPixels(0,0,canvas.width,canvas.height,WebGL2RenderingContext.RGBA,WebGL2RenderingContext.UNSIGNED_BYTE,data);return data;};
  const red=(p,i)=>p[i]>60&&p[i]>2*p[i+2];
  const plain=pixels();S.bodies[0].pattern='stripes';meshes[0].stripes=true;three.reshape('body:0');const striped=pixels();
  let body=0,darker=0,highlight=0;
  // A pixel of the body whose four neighbours are of it too: at the silhouette the canvas's
  // multisampling blends the backdrop into the body's colour.
  const W=4*canvas.width,inside=i=>[i,i-4,i+4,i-W,i+W].every(j=>j>=0&&j<plain.length&&red(plain,j));
  for(let i=0;i<plain.length;i+=4){if(!inside(i))continue;body++;
   if(striped[i]<plain[i]*0.7)darker++;
   if(plain[i+1]>0.13*255+12)highlight++;}
  result.body=body;result.darker=darker;result.highlight=highlight;result.glError=canvas.getContext('webgl2').getError();
 }catch(e){result.error=String(e);}
 const out=document.createElement('pre');out.id='light-result';out.textContent=JSON.stringify(result);document.body.append(out);
},100));
"""
    page = page.replace(FIRST_DRAW, checks + FIRST_DRAW)
    path = tmp_path / "light.html"
    path.write_text(page, encoding="utf8")
    result = browser_result(
        browser, tmp_path, page, "light-result", path=path, window="900,700", budget_ms=3000,
        timeout=50
    )  # fmt: skip
    assert "error" not in result, result
    assert result["glError"] == 0
    assert result["body"] > 200, result
    # Stripes darken a share of the body's pixels, not all of them and not none.
    assert 0.15 * result["body"] < result["darker"] < 0.7 * result["body"], result
    # No pixel's green rises above what the colour and its light alone give: a highlight, which
    # whitens a face toward the light, would lift it where the sphere turns toward the key.
    assert result["highlight"] == 0, result
