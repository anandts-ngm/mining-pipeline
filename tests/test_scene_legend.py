"""The 3-D view's legend as a switch of its layers: it lists only what is shown, in the layer
tree's order and words; a press on an entry (or Enter or Space on it) hides its layers in step
with the tree and keeps the entry, dimmed, to show them again; "Show the hidden entries" shows
them all again; a layer shown again from the tree is an ordinary entry once more; in English and
in Mongolian."""

from __future__ import annotations

from mining_pipeline.core.datasets.scientific_scene import encode_display_surface
from mining_pipeline.products.scene_browser import render_scene_html
from tests.helpers.browser import before_first_draw, browser_result, require_browser
from tests.test_scene_deposit_glow import _sphere
from tests.test_scene_search import _view


def _legend_view() -> dict:
    """The search box's view (seven deposit bodies, a historical hole, a hidden IP line layer,
    the ground's picture) with a chargeability shell of a joint 3-D IP model besides."""

    scene = _view()
    points, faces = _sphere((400.0, 300.0, -150.0), 80.0)
    scene["bodies"].append(
        {"name": "Chargeability shell", "quantity": "chargeability", "level": 12.5, "unit": "mV/V",
         "level_kind": "absolute", "colour": [0.97, 0.88, 0.15], "category": "ip", "scope": "joint",
         "scope_area": "East", "scope_method": "3-D IP", "visible_default": True, "parts": [],
         **encode_display_surface(points, faces)}
    )  # fmt: skip
    return scene


CHECKS = r"""
window.addEventListener('load',()=>setTimeout(()=>{
 const result={};
 try{
  document.querySelector('[data-panel=legend]').click();
  const shell=S.bodies.length-1;
  const keys=()=>[...document.querySelectorAll('#legend-layers [data-legend]')].map(e=>[e.dataset.legend,e.getAttribute('aria-pressed')]);
  const item=key=>document.querySelector(`#legend-layers [data-legend="${CSS.escape(key)}"]`);
  const button=()=>{const b=document.getElementById('legend-show-hidden');return b&&b.checkVisibility()?b.textContent:null;};
  const tick=selector=>document.querySelector(selector).checked;
  result.opening=keys();result.hint=document.getElementById('legend-hint').textContent;
  result.roles=[item('deposits').getAttribute('role'),item('deposits').tabIndex];
  // A press on the shell's entry hides the shell, in the tree too; the entry stays, off.
  item(`body:${shell}`).click();
  result.shellOff=[visible[shell],tick(`input[data-i="${shell}"]`),item(`body:${shell}`)?.getAttribute('aria-pressed'),item(`body:${shell}`)?.classList.contains('off'),button()];
  // Enter on the deposit bodies' entry hides every deposit body shown.
  const deposits=item('deposits');deposits.focus();deposits.dispatchEvent(new KeyboardEvent('keydown',{key:'Enter',bubbles:true}));
  result.depositsOff=[S.bodies.map((_,i)=>visible[i]).slice(0,7).every(v=>!v),item('deposits')?.getAttribute('aria-pressed'),document.activeElement===item('deposits'),button()];
  // Space on the hidden shell's entry shows it again.
  const off=item(`body:${shell}`);off.focus();off.dispatchEvent(new KeyboardEvent('keydown',{key:' ',bubbles:true}));
  result.shellOn=[visible[shell],tick(`input[data-i="${shell}"]`),item(`body:${shell}`).getAttribute('aria-pressed'),button()];
  // Show the hidden entries: the deposit bodies shown again.
  document.getElementById('legend-show-hidden').click();
  result.allShown=[S.bodies.map((_,i)=>visible[i]).slice(0,7).every(v=>v),button(),keys().filter(([,pressed])=>pressed==='false').length];
  // The ground image's entry hides the image (None in its list) and shows it again.
  item('ground').click();result.groundOff=[surfaceIndex,document.getElementById('drape').value,item('ground').getAttribute('aria-pressed'),document.getElementById('surface-name').textContent];
  item('ground').click();result.groundOn=[surfaceIndex,document.getElementById('drape').value];
  // A layer hidden from the legend and shown again from the tree is an ordinary entry again.
  item(`body:${shell}`).click();const own=document.querySelector(`#hud input[data-i="${shell}"]`);own.checked=true;own.dispatchEvent(new Event('change'));
  result.fromTree=[item(`body:${shell}`).getAttribute('aria-pressed'),button()];
  // A layer the tree hides leaves the legend.
  own.checked=false;own.dispatchEvent(new Event('change'));result.treeHidden=item(`body:${shell}`);
  // A layer the tree shows joins it in the tree's order.
  const lines=document.querySelector('#hud input[data-ov="0"]');lines.checked=true;lines.dispatchEvent(new Event('change'));result.withLines=keys().map(([key])=>key);
  // In Mongolian.
  item('deposits').click();SceneI18n.set('mn');result.mongolian=[document.getElementById('legend-hint').textContent,button()];
 }catch(e){result.error=String(e&&e.stack||e);}
 const out=document.createElement('pre');out.id='legend-result';out.textContent=JSON.stringify(result);document.body.append(out);
},500));
"""


def test_the_legend_switches_the_layers_it_explains(tmp_path):
    browser = require_browser("the legend's switches")
    page = before_first_draw(render_scene_html(_legend_view()), CHECKS)
    result = browser_result(
        browser, tmp_path, page, "legend-result", window="1400,900", budget_ms=8000, timeout=120
    )
    assert "error" not in result, result["error"]
    shell = "body:7"
    # In the tree's order: the deposit bodies, the drilled holes, the IP model's shell, the ground
    # image (under Maps and remote sensing).
    assert result["opening"] == [
        ["deposits", "true"],
        ["holes", "true"],
        [shell, "true"],
        ["ground", "true"],
    ]
    assert result["hint"] == "A press on an entry hides its layers; another shows them again."
    assert result["roles"] == ["button", 0]
    assert result["shellOff"] == [False, False, "false", True, "Show the hidden entries (1)"]
    assert result["depositsOff"] == [True, "false", True, "Show the hidden entries (2)"]
    assert result["shellOn"] == [True, True, "true", "Show the hidden entries (1)"]
    assert result["allShown"] == [True, None, 0]
    assert result["groundOff"] == [-1, "-1", "false", "Ground"]
    assert result["groundOn"] == [0, "0"]
    assert result["fromTree"] == ["true", None]
    assert result["treeHidden"] is None
    assert result["withLines"] == ["deposits", "holes", "ground", "outline:IP lines"]
    assert result["mongolian"] == [
        "Тэмдэглэгээн дээр дарвал түүний давхаргууд нуугдана; дахин дарвал буцаж харагдана.",
        "Нуусан тэмдэглэгээнүүдийг харуулах (1)",
    ]
