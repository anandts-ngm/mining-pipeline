"""Hover cards in the 3-D view: the pointer resting on a hole, a deposit body, a shell or a line
for a moment shows a small card by it, naming the feature, its kind and one or two key values,
read through the inspector's pick; moving off, a press or a panel over the point hides it; the
deposit body named only on hover (its run ranks barren ground first and it does not glow) under
the pointer is still named; in English and in Mongolian."""

from __future__ import annotations

from mining_pipeline.products.scene_browser import render_scene_html
from tests.helpers.browser import before_first_draw, browser_result, require_browser
from tests.test_scene_deposit_glow import DEPTH, FIRST, SPACING
from tests.test_scene_search import _view

CHECKS = r"""
window.addEventListener('load',()=>setTimeout(async()=>{
 const result={};
 const sleep=ms=>new Promise(resolve=>setTimeout(resolve,ms));
 try{
  panels.show(null);camera.orient(0,0);draw();
  const card=document.getElementById('hover-card');
  const move=(x,y,buttons=0)=>canvas.dispatchEvent(new PointerEvent('pointermove',{bubbles:true,clientX:x,clientY:y,buttons,pointerType:'mouse'}));
  const read=()=>card.hidden?null:[card.querySelector('b').textContent,card.querySelector('small').textContent,[...card.querySelectorAll('dt')].map((dt,k)=>[dt.textContent,card.querySelectorAll('dd')[k].textContent])];
  // Rests on the point (east, north, height) for the card's time and reads the card.
  const rest=async(east,north,height)=>{const at=project(east,north,height);move(at.x,at.y);await sleep(SceneHover.REST_MS+150);return {card:read(),at:[at.x,at.y]};};
  const body=await rest(__FIRST__,0,__DEPTH__);result.body=body.card;
  result.shownBeforeRest=(()=>{move(body.at[0]+40,body.at[1]);return read();})();
  // Moving off hides it at once; a press hides it.
  const again=await rest(__FIRST__,0,__DEPTH__);move(again.at[0]+12,again.at[1]);result.movedOff=read();
  await rest(__FIRST__,0,__DEPTH__);window.dispatchEvent(new PointerEvent('pointerdown',{bubbles:true}));result.pressed=read();
  // A hole.
  result.hole=(await rest(600,200,-60)).card;
  // Nothing under the pointer: no card.
  result.empty=(await rest(__FIRST__+__SPACING__/2,300,0)).card;
  // A body named on hover under the pointer is named as before; one that glows is named
  // at all times, so resting on it changes nothing.
  await rest(__FIRST__+4*__SPACING__,0,__DEPTH__);result.glowing=hoveredBody;
  await rest(__FIRST__+5*__SPACING__,0,__DEPTH__);result.onHover=hoveredBody;
  // A panel over the point: no card.
  panels.show('details');draw();const covered=document.getElementById('dock').getBoundingClientRect(),seen=project(__FIRST__,0,__DEPTH__);
  // The body carried under the panel, where it is still picked.
  camera.pan(covered.left+120-seen.x,covered.top+20-seen.y,canvas.clientHeight,displayed(__FIRST__,0,__DEPTH__));draw();
  const under=project(__FIRST__,0,__DEPTH__);result.underPanel=[under.x>covered.left&&under.x<covered.right&&under.y>covered.top&&under.y<covered.bottom,inspector.pick(under.x,under.y)?.key];
  move(under.x,under.y);await sleep(SceneHover.REST_MS+150);result.covered=read();panels.show(null);
  // In Mongolian.
  SceneI18n.set('mn');result.mongolian=(await rest(__FIRST__,0,__DEPTH__)).card;
 }catch(e){result.error=String(e&&e.stack||e);}
 const out=document.createElement('pre');out.id='hover-result';out.textContent=JSON.stringify(result);document.body.append(out);
},500));
"""
for name, value in (("FIRST", FIRST), ("DEPTH", DEPTH), ("SPACING", SPACING)):
    CHECKS = CHECKS.replace(f"__{name}__", str(value))


def test_a_card_names_what_the_pointer_rests_on(tmp_path):
    browser = require_browser("the hover cards")
    page = before_first_draw(render_scene_html(_view()), CHECKS)
    result = browser_result(
        browser, tmp_path, page, "hover-result", window="1400,900", budget_ms=15000, timeout=120
    )
    assert "error" not in result, result["error"]
    # A deposit body's card holds the first two of its details' essentials.
    assert result["body"] == [
        "#1 B0",
        "Deposit-hypothesis body",
        [
            ["Leading deposit model", "Porphyry Cu-Mo(-Au) stockwork, 70 %"],
            ["Barren ground", "25 %"],
        ],
    ]  # fmt: skip
    assert result["shownBeforeRest"] is None
    assert result["movedOff"] is None and result["pressed"] is None
    assert result["hole"] == [
        "ZHDH2601",
        "Historical drill hole",
        [["Depth", "150 m"], ["Area", "East"]],
    ]
    assert result["empty"] is None
    assert result["glowing"] == -1 and result["onHover"] == 5
    assert result["underPanel"] == [True, "body:0"] and result["covered"] is None
    title, kind, rows = result["mongolian"]
    assert title == "#1 B0" and kind == "Ордын таамаглалын биет"
    assert rows == [
        ["Тэргүүлэх ордын загвар", "Порфирын Cu-Mo(-Au) штокверк, 70 %"],
        ["Хүдэржилтгүй чулуулаг", "25 %"],
    ]
