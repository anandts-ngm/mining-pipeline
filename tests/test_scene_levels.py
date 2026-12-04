"""One level of each quantity of a model at a time in the 3-D view, and nothing see-through but by
the reader's choice (the owner's decision of 3 December 2026): ticking a level of a quantity
hides that quantity's other levels in the same model and no other shell, an area's switch shows
one level of each quantity again, its leading one, and a geological surface is drawn solid, under
the page's own WebGL and under three.js alike."""

from __future__ import annotations

import numpy as np
import pytest

from mining_pipeline.core.datasets.scientific_scene import encode_display_surface
from mining_pipeline.products.scene_browser import render_scene_html
from tests.helpers.browser import before_first_draw, browser_result, require_browser
from tests.helpers.scenes import _scene
from tests.test_scene_outlines import _cube

CHECKS = r"""
window.addEventListener('load',()=>setTimeout(()=>{
 const result={engine:engineName};
 const context=engineName==='three'?canvas.getContext('webgl2'):gl;
 try{
  showGround=showFloor=false;
  const shown=()=>S.bodies.map((_,i)=>!!visible[i]);
  const ticks=()=>S.bodies.map((_,i)=>document.querySelector(`#hud input[data-i="${i}"]`).checked);
  const tick=i=>document.querySelector(`#hud input[data-i="${i}"]`).click();
  result.opening=[shown(),ticks()];
  result.note=[...document.querySelectorAll('#hud .grpnote')].map(n=>n.textContent).filter(t=>t.startsWith('One level'));
  tick(1);result.higher=[shown(),ticks()];
  tick(2);tick(2);result.other=shown();
  tick(1);result.none=shown();
  // The area's switch, remembering nothing, shows each quantity at its leading level alone.
  const area=document.querySelector('#layers-magnetics details.area-group>summary>input');
  area.click();result.area=[shown(),area.checked?'all':area.indeterminate?'some':'none'];
  // A geological surface in front of a shell hides it, as a solid does.
  const W=canvas.width,H=canvas.height;
  const pixels=()=>{draw();const data=new Uint8Array(W*H*4);context.readPixels(0,0,W,H,context.RGBA,context.UNSIGNED_BYTE,data);return data;};
  const only=(bodies,geology)=>{S.bodies.forEach((_,i)=>{visible[i]=bodies.includes(i);});geoVisible[0]=geology;return pixels();};
  const empty=only([],false),body=only([0],false),surface=only([],true),both=only([0],true);
  const drawn=(p,i)=>Math.abs(p[i]-empty[i])+Math.abs(p[i+1]-empty[i+1])+Math.abs(p[i+2]-empty[i+2])>60;
  let overlap=-1;for(let i=4*(W*20+20);i<W*H*4-4*W*20;i+=4)if(drawn(body,i)&&drawn(surface,i)){overlap=i;break;}
  const rgb=(p,i)=>[p[i],p[i+1],p[i+2]];
  result.geology=overlap<0?null:[rgb(surface,overlap),rgb(both,overlap),rgb(body,overlap)];
  result.glError=context.getError();
 }catch(e){result.error=String(e&&e.stack||e);}
 const out=document.createElement('pre');out.id='levels-result';out.textContent=JSON.stringify(result);document.body.append(out);
},300));
"""


def _levels_view() -> dict:
    """Two susceptibility levels of one magnetic model, its 0.01 SI level leading, and a
    chargeability shell of an IP model in the same area; a geological surface between the
    camera (looking from the south-west, from above) and the lower susceptibility level."""

    scene = _scene()
    scene["drillholes"] = []
    scene["geology"] = [
        {
            "name": "Granodiorite",
            "colour": [0.2, 0.6, 0.3],
            "visible_default": True,
            **encode_display_surface(*_cube((-110.0, -95.0, 95.0), 30.0)),
        }
    ]
    common = {"unit": "SI", "level_kind": "absolute", "parts": [], "scope_area": "North"}
    magnetic = {**common, "quantity": "susceptibility", "category": "magnetics",
                "scope": "mag-r1: block_GROUND_A", "scope_method": "ground magnetics"}  # fmt: skip
    scene["bodies"] = [
        {**magnetic, "name": "Susceptibility 0.01", "level": 0.01, "colour": [0.85, 0.13, 0.13],
         "visible_default": True, "leading": True,
         **encode_display_surface(*_cube((-40.0, 20.0, 0.0), 40.0))},
        {**magnetic, "name": "Susceptibility 0.02", "level": 0.02, "colour": [0.7, 0.05, 0.2],
         "visible_default": False, "leading": False,
         **encode_display_surface(*_cube((-40.0, 20.0, 0.0), 20.0))},
        {**common, "name": "Chargeability 12.5", "quantity": "chargeability", "level": 12.5,
         "unit": "mV/V", "category": "ip", "scope": "ip-r1: IP_3D", "scope_method": "3-D IP",
         "colour": [0.97, 0.88, 0.15], "visible_default": True, "leading": True,
         **encode_display_surface(*_cube((60.0, 60.0, -40.0), 25.0))},
    ]  # fmt: skip
    return scene


@pytest.mark.parametrize("engine", ["webgl", "three"])
def test_one_level_of_a_quantity_shows_at_a_time_and_geology_is_solid(tmp_path, engine):
    browser = require_browser("one level of a quantity at a time")
    page = before_first_draw(render_scene_html(_levels_view()), CHECKS)
    path = tmp_path / f"levels_{engine}.html"
    url = path.as_uri() + ("?engine=three" if engine == "three" else "")
    result = browser_result(
        browser, tmp_path, page, "levels-result", budget_ms=5000, timeout=120, path=path, url=url
    )
    assert "error" not in result, result["error"]
    assert result["engine"] == engine
    assert result["glError"] == 0
    assert result["opening"] == [[True, False, True], [True, False, True]]
    assert result["note"] == [
        "One level of each quantity of a model is shown at a time: ticking a level hides the others."
    ]
    # Ticking the higher level hides the lower one, its tick with it, and leaves the IP model's
    # shell, another model's quantity, as it was.
    assert result["higher"] == [[False, True, True], [False, True, True]]
    assert result["other"] == [False, True, True]
    assert result["none"] == [False, False, True]
    # The area's tick shows a dash: one level of each quantity, not all its layers, is shown.
    assert result["area"] == [[True, False, True], "some"]
    # Where the surface lies in front of the shell, the shell does not show through it.
    assert result["geology"] is not None, result
    surface, both, body = (np.array(value, float) for value in result["geology"])
    assert np.abs(both - surface).max() <= 2, result["geology"]
    assert np.abs(body - surface).max() > 60
