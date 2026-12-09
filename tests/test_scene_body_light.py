"""Bodies in the 3-D view: magnetic shells in their level's colour on the susceptibility scale,
magnetisation amplitude striped, and a matte light, without a highlight, so a shell reads as a
solid and not as glazed plastic."""

from __future__ import annotations

import numpy as np

from mining_pipeline.products import color_ramps
from mining_pipeline.products.scene_browser import render_scene_html
from mining_pipeline.products.scene_compose import SHELL_PATTERNS, shell_colour
from tests.helpers.browser import FIRST_DRAW, browser_result, require_browser
from tests.helpers.scenes import _scene
from tests.test_scene_frame_and_ground import _cells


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


def test_a_striped_shell_shows_in_the_rendered_body_without_a_highlight(tmp_path):
    """Two like balls of model cells seen from above, the right one striped: the stripes darken
    a share of its pixels, not all of them and not none, and neither shows a highlight, since
    the matte light gives no pixel more green than its colour and its light alone give."""

    browser = require_browser("striped shells and the matte body")
    scene = _scene()
    scene["drillholes"] = []
    scene["geology"] = []
    scene["bounds"].update(emin=-200, emax=200)
    body = {**scene["bodies"][0], "colour": [0.85, 0.13, 0.13]}
    scene["bodies"] = [
        {**body, "name": "Plain", "cell_mask": _cells((-80.0, 0.0, -60.0), 60.0, 10.0, round_=True)},
        {**body, "name": "Striped", "pattern": "stripes",
         "cell_mask": _cells((80.0, 0.0, -60.0), 60.0, 10.0, round_=True)},
    ]  # fmt: skip
    page = render_scene_html(scene)
    checks = r"""
window.addEventListener('load',()=>setTimeout(()=>{
 const result={};
 const finish=()=>{const out=document.createElement('pre');out.id='light-result';out.textContent=JSON.stringify(result);document.body.append(out);};
 const wait=()=>{try{
  if(three?.pending()!==0){draw();setTimeout(wait,20);return;}
  draw();const gl=canvas.getContext('webgl2'),W=canvas.width,H=canvas.height,p=new Uint8Array(W*H*4);
  gl.readPixels(0,0,W,H,gl.RGBA,gl.UNSIGNED_BYTE,p);
  const red=i=>p[i]>60&&p[i]>2*p[i+2];
  // A pixel of a body whose four neighbours are of it too: at the silhouette the canvas's
  // multisampling blends the backdrop into the body's colour.
  const inside=i=>[i,i-4,i+4,i-4*W,i+4*W].every(j=>j>=0&&j<p.length&&red(j));
  const middle=project(0,0,-60).x*W/canvas.clientWidth;
  const plain=[],striped=[];let highlight=0;
  for(let i=0;i<p.length;i+=4){if(!inside(i))continue;(((i/4)%W)<middle?plain:striped).push(p[i]);
   if(p[i+1]>0.13*255+12)highlight++;}
  // The plain ball's tops, its commonest red, are the light a face turned up takes.
  const counts=new Map();plain.forEach(v=>counts.set(v,(counts.get(v)||0)+1));
  const top=[...counts].sort((a,b)=>b[1]-a[1])[0][0];
  Object.assign(result,{plain:plain.length,striped:striped.length,top,highlight,
   plainDarker:plain.filter(v=>v<0.7*top).length,darker:striped.filter(v=>v<0.7*top).length,
   glError:gl.getError()});
  finish();
 }catch(e){result.error=String(e);finish();}};
 showGround=showFloor=showDepths=false;bodyAlpha=1;camera.orient(0,0);wait();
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
    assert result["plain"] > 200 and result["striped"] > 200, result
    # Stripes darken a share of the striped ball's pixels, not all of them and not none; the
    # plain ball, seen from above, is almost all its tops.
    assert 0.15 * result["striped"] < result["darker"] < 0.7 * result["striped"], result
    assert result["plainDarker"] < 0.15 * result["plain"], result
    # No pixel's green rises above what the colour and its light alone give: a highlight, which
    # whitens a face toward the light, would lift it.
    assert result["highlight"] == 0, result
