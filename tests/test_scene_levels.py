"""Every level of a quantity in the 3-D view is a layer of its own (the owner's decision of 9
December 2026, which removed the rule of 3 December 2026 that showed one level of each quantity
of a model at a time): every shell opens shown, ticking one level shows or hides it alone, an
area's switch hides every level it holds and shows every one again, and a geological surface is
drawn solid."""

from __future__ import annotations

import numpy as np

from mining_pipeline.core.datasets.scientific_scene import encode_display_surface
from mining_pipeline.products.scene_browser import render_scene_html
from tests.helpers.browser import before_first_draw, browser_result, require_browser
from tests.helpers.scenes import _scene
from tests.test_scene_isolation import cube_cells
from tests.test_scene_opening import _cube

CHECKS = r"""
window.addEventListener('load',()=>setTimeout(async()=>{
 const result={};
 const context=canvas.getContext('webgl2');
 try{
  showGround=showFloor=false;
  const settle=async()=>{for(let k=0;k<100;k++){draw();if(three.pending()===0)return;await new Promise(r=>setTimeout(r,50));}};
  await settle();
  const shown=()=>S.bodies.map((_,i)=>!!visible[i]);
  const ticks=()=>S.bodies.map((_,i)=>document.querySelector(`#hud input[data-i="${i}"]`).checked);
  const tick=i=>document.querySelector(`#hud input[data-i="${i}"]`).click();
  result.opening=[shown(),ticks()];
  result.note=[...document.querySelectorAll('#hud .grpnote')].map(n=>n.textContent).filter(t=>t.startsWith('One level'));
  tick(1);result.lower=[shown(),ticks()];
  tick(1);result.again=shown();
  // The area's switch, all its layers shown, hides them all; pressed again, it shows every
  // level again, not one of each quantity.
  const area=document.querySelector('#layers-magnetics details.area-group>summary>input');
  const state=()=>area.checked?'all':area.indeterminate?'some':'none';
  area.click();result.areaOff=[shown(),state()];
  area.click();result.areaOn=[shown(),state()];
  await settle();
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
    """Two susceptibility levels of one magnetic model and a chargeability shell of an IP model
    in the same area, each drawn from its cells and shown when the page opens, as the view opens
    every shell; a geological surface between the camera (looking from the south-west, from
    above) and the lower susceptibility level."""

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
    common = {"unit": "SI", "level_kind": "absolute", "parts": [], "scope_area": "North",
              "visible_default": True}  # fmt: skip
    magnetic = {**common, "quantity": "susceptibility", "category": "magnetics",
                "scope": "mag-r1: block_GROUND_A", "scope_method": "ground magnetics"}  # fmt: skip
    scene["bodies"] = [
        {**magnetic, "name": "Susceptibility 0.01", "level": 0.01, "colour": [0.85, 0.13, 0.13],
         "leading": True, "cell_mask": cube_cells((-40.0, 20.0, 0.0), 40.0)},
        {**magnetic, "name": "Susceptibility 0.02", "level": 0.02, "colour": [0.7, 0.05, 0.2],
         "leading": False, "cell_mask": cube_cells((-40.0, 20.0, 0.0), 20.0)},
        {**common, "name": "Chargeability 12.5", "quantity": "chargeability", "level": 12.5,
         "unit": "mV/V", "category": "ip", "scope": "ip-r1: IP_3D", "scope_method": "3-D IP",
         "colour": [0.97, 0.88, 0.15], "leading": True,
         "cell_mask": cube_cells((60.0, 60.0, -40.0), 25.0, cell=12.5)},
    ]  # fmt: skip
    return scene


def test_every_level_of_a_quantity_is_its_own_layer_and_geology_is_solid(tmp_path):
    browser = require_browser("every level of a quantity is its own layer")
    page = before_first_draw(render_scene_html(_levels_view()), CHECKS)
    path = tmp_path / "levels.html"
    url = path.as_uri()
    result = browser_result(
        browser, tmp_path, page, "levels-result", budget_ms=5000, timeout=120, path=path, url=url
    )
    assert "error" not in result, result["error"]
    assert result["glError"] == 0
    # Every level opens shown, and no note says that one level is shown at a time.
    assert result["opening"] == [[True, True, True], [True, True, True]]
    assert result["note"] == []
    # Ticking a level hides it alone and shows it alone again: the other level of its quantity
    # stays as it was.
    assert result["lower"] == [[True, False, True], [True, False, True]]
    assert result["again"] == [True, True, True]
    # The magnetic area's switch hides both its levels and shows both again; the IP shell, under
    # another method, is left as it was.
    assert result["areaOff"] == [[False, False, True], "none"]
    assert result["areaOn"] == [[True, True, True], "all"]
    # Where the surface lies in front of the shell, the shell does not show through it.
    assert result["geology"] is not None, result
    surface, both, body = (np.array(value, float) for value in result["geology"])
    assert np.abs(both - surface).max() <= 2, result["geology"]
    assert np.abs(body - surface).max() > 60
