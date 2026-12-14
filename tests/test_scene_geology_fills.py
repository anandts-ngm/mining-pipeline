"""A filled layer of the mapped geology in the 3-D view: each ring laid on the ground in its
class's colour with its holes left open, hidden with its layer, and a pick inside a ring opening
that ring (``overlay:<layer>:<ring>``)."""

from __future__ import annotations

from mining_pipeline.products.scene_browser import render_scene_html
from tests.helpers.browser import before_first_draw, browser_result, require_browser
from tests.test_scene_opening import _licence, _terrain

#: The classes' colours: a green unit and a red one, both far from the grey ground.
GREEN, RED = [0.1, 0.7, 0.2], [0.8, 0.1, 0.1]


def _view() -> dict:
    """Flat ground with a map of two units: a green ring 400 m square with a hole 100 m square
    at its middle, and a red ring 50 m square west of it."""

    scene = _licence()
    _terrain(scene)
    scene["bodies"] = []
    square = lambda west, south, side: [  # noqa: E731
        [west, south], [west + side, south], [west + side, south + side], [west, south + side],
        [west, south],
    ]  # fmt: skip
    scene["overlays"] = [
        {"name": "Licence map", "title": "Licence map", "category": "geology",
         "geology_group": "Lithology", "fill": True, "label_role": "feature", "visible_default": True,
         "classes": [{"key": "G1", "colour": GREEN, "label": "G1: Granite", "count": 1},
                     {"key": "S1", "colour": RED, "label": "S1: Schist", "count": 1}],
         "rings": [{"pts": square(-200, -200, 400), "holes": [square(-50, -50, 100)], "cls": "G1",
                    "label": "G1", "attributes": {"unit": "G1"}},
                   {"pts": square(-400, -25, 50), "cls": "S1", "label": "S1", "attributes": {"unit": "S1"}}]},
    ]  # fmt: skip
    return scene


CHECKS = r"""
window.addEventListener('load',()=>setTimeout(()=>{
 const result={};
 const done=()=>{const out=document.createElement('pre');out.id='fills';out.textContent=JSON.stringify(result);document.body.append(out);};
 const context=canvas.getContext('webgl2');
 const wait=()=>{try{draw();if(three.pending()!==0||!overlayFeatures.length){setTimeout(wait,20);return;}
  camera.orient(0,0);camera.frame([-50-O[0],0-O[1],0-O[2]],700);
  const read=()=>{draw();const data=new Uint8Array(canvas.width*canvas.height*4);context.readPixels(0,0,canvas.width,canvas.height,context.RGBA,context.UNSIGNED_BYTE,data);
   const at=(e,n)=>{const p=project(e,n,0),i=4*((canvas.height-1-Math.round(p.y))*canvas.width+Math.round(p.x));return [data[i],data[i+1],data[i+2]];};
   return {green:at(120,0),hole:at(-30,30),outside:at(320,0),red:at(-375,0)};};
  const picked=(e,n)=>{draw();const p=project(e,n,0),box=canvas.getBoundingClientRect(),x=box.left+p.x,y=box.top+p.y;
   return [three.under(x,y)?.first()?.key??null,inspector.pick(x,y)?.key??null];};
  result.shown=read();
  result.picks={green:picked(120,0),hole:picked(-30,30),red:picked(-375,0)};
  const tick=document.querySelector('#hud input[data-ov="0"]');tick.click();result.hidden=read();tick.click();
  result.glError=context.getError();
 }catch(e){result.error=String(e&&e.stack||e);}
 done();};
 wait();
},300));
"""


def test_a_geology_fill_lays_each_ring_in_its_class_colour_with_its_holes_open(tmp_path):
    browser = require_browser("the mapped geology's fills")
    page = before_first_draw(render_scene_html(_view()), CHECKS)
    result = browser_result(browser, tmp_path, page, "fills", window="1200,800", budget_ms=6000)
    assert "error" not in result and result["glError"] == 0, result
    shown, hidden = result["shown"], result["hidden"]
    # The rings are filled in their classes' colours, shaded by the relief as the ground is;
    # the hole and the ground beyond the rings are the ground as the layer hidden leaves it.
    for place, ink in (("green", 1), ("red", 0)):
        for other in {0, 1, 2} - {ink}:
            lead = shown[place][ink] - shown[place][other]
            assert lead > 30 + hidden[place][ink] - hidden[place][other], (place, shown, hidden)
    for place in ("hole", "outside"):
        assert max(abs(a - b) for a, b in zip(shown[place], hidden[place], strict=True)) <= 4
    # A pick inside a ring opens that ring; one in the hole opens no ring.
    assert result["picks"]["green"] == ["overlay:0:0", "overlay:0:0"], result["picks"]
    assert result["picks"]["red"] == ["overlay:0:1", "overlay:0:1"], result["picks"]
    assert not any(str(key).startswith("overlay:") for key in result["picks"]["hole"]), result
