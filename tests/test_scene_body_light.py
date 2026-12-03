"""Bodies in the 3-D view: magnetic shells in the field maps' anomaly colours, magnetisation
amplitude striped, and a matte light, without a highlight, so a shell reads as a solid and not
as glazed plastic."""

from __future__ import annotations

import base64

import numpy as np

from mining_pipeline.products import color_ramps
from mining_pipeline.products.scene_browser import render_scene_html
from mining_pipeline.products.scene_compose import SHELL_PATTERNS, SHELL_POSITIONS, shell_colour
from tests.helpers.browser import FIRST_DRAW, browser_result, require_browser
from tests.helpers.scenes import _scene


def test_magnetic_shells_take_the_field_maps_anomaly_end_and_stay_apart():
    """Both magnetic quantities draw their shells in the warm end of the TMI and RTP maps' rainbow,
    the colours a high takes there: susceptibility steps from vermilion (its lowest cutoff,
    0.01 SI) to crimson, so nested shells read hotter inwards, and magnetisation amplitude takes
    the magenta side. No magnetic shell passes for a chargeability shell."""

    for quantity in ("susceptibility", "mvi_amplitude"):
        for position in (*SHELL_POSITIONS[quantity][0], *SHELL_POSITIONS[quantity][1]):
            assert position >= 0.78
        red, green, blue = shell_colour(quantity, 97.0)
        assert red > 0.7 and green < 0.2, (quantity, red, green, blue)
        assert shell_colour(quantity, 97.0) == color_ramps.sample(
            color_ramps.palette_of("reduced_to_pole"), SHELL_POSITIONS[quantity][0][1]
        )
    susceptibility = [shell_colour("susceptibility", p) for p in (90.0, 97.0)]
    amplitude = [shell_colour("mvi_amplitude", p) for p in (90.0, 97.0)]
    # The lowest absolute cutoff is vermilion, the next crimson: each step inwards reads hotter,
    # the two far enough apart to tell, and neither near the chargeability shells' colours.
    from skimage.color import deltaE_ciede2000, rgb2lab

    def lab(rgb):
        return rgb2lab(np.array([[rgb]], float))[0, 0]

    low, high = (shell_colour("susceptibility", level_kind="absolute", rank=r) for r in (0, 1))
    assert low[1] > high[1] and deltaE_ciede2000(lab(low), lab(high)) > 15
    chargeable = [
        color_ramps.sample("chargeability", position)
        for pair in SHELL_POSITIONS["chargeability"]
        for position in pair
    ]
    for magnetic in (low, high):
        assert min(deltaE_ciede2000(lab(magnetic), lab(c)) for c in chargeable) > 20
    # Amplitude is bluer (more magenta) than any susceptibility shell, so the two stay apart.
    assert min(c[2] for c in amplitude) > max(c[2] for c in susceptibility)
    assert color_ramps.palette_of("susceptibility") != color_ramps.palette_of("reduced_to_pole")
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
  const pixels=()=>{draw();const data=new Uint8Array(canvas.width*canvas.height*4);gl.readPixels(0,0,canvas.width,canvas.height,gl.RGBA,gl.UNSIGNED_BYTE,data);return data;};
  const red=(p,i)=>p[i]>60&&p[i]>2*p[i+2];
  const plain=pixels();meshes[0].stripes=true;const striped=pixels();
  let body=0,darker=0,highlight=0;
  for(let i=0;i<plain.length;i+=4){if(!red(plain,i))continue;body++;
   if(striped[i]<plain[i]*0.7)darker++;
   if(plain[i+1]>0.13*255+12)highlight++;}
  result.body=body;result.darker=darker;result.highlight=highlight;result.glError=gl.getError();
 }catch(e){result.error=String(e);}
 const out=document.createElement('pre');out.id='light-result';out.textContent=JSON.stringify(result);document.body.append(out);
},100));
"""
    page = page.replace(FIRST_DRAW, checks + FIRST_DRAW)
    path = tmp_path / "light.html"
    path.write_text(page, encoding="utf8")
    result = browser_result(
        browser, tmp_path, page, "light-result", path=path, window="900,700", budget_ms=3000,
        timeout=50, headless="--headless",
    )  # fmt: skip
    assert "error" not in result, result
    assert result["glError"] == 0
    assert result["body"] > 200, result
    # Stripes darken a share of the body's pixels, not all of them and not none.
    assert 0.15 * result["body"] < result["darker"] < 0.7 * result["body"], result
    # No pixel's green rises above what the colour and its light alone give: a highlight, which
    # whitens a face toward the light, would lift it where the sphere turns toward the key.
    assert result["highlight"] == 0, result
