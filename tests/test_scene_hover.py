"""What lies under the pointer in the 3-D view: moving over a hole, a deposit body, a shell or a
line shows a small card by the pointer at the next frame, with no rest, naming the feature, its
kind and one or two key values, and the card follows the pointer; the body under the pointer is
outlined lightly; moving onto nothing, a press or a panel over the point hides the card; where
features stack along the ray the card lists them nearest first, the step key moves the card and
the highlight through them and a click opens the one highlighted; the card says in a line of the
glossary what its kind of feature means, since its words cannot be hovered; in English and in
Mongolian."""

from __future__ import annotations

from mining_pipeline.products.scene_browser import render_scene_html
from tests.helpers.browser import before_first_draw, browser_result, require_browser
from tests.test_scene_deposit_glow import DEPTH, FIRST, SPACING
from tests.test_scene_search import _view
from tests.test_scene_three_engine import OUTLINE_RGB

CHECKS = r"""
window.addEventListener('load',()=>setTimeout(async()=>{
 const result={};
 const sleep=ms=>new Promise(resolve=>setTimeout(resolve,ms));
 try{
  // Nothing under the pointer is read while the camera moves: each check starts with it at rest.
  const still=()=>sleep(200);
  panels.show(null);camera.orient(0,0);draw();await still();
  const card=document.getElementById('hover-card'),context=canvas.getContext('webgl2');
  const move=(x,y,buttons=0)=>canvas.dispatchEvent(new PointerEvent('pointermove',{bubbles:true,clientX:x,clientY:y,buttons,pointerType:'mouse'}));
  const read=()=>card.hidden?null:[card.querySelector('b').textContent,card.querySelector('small').textContent,[...card.querySelectorAll('dt')].map((dt,k)=>[dt.textContent,card.querySelectorAll('dd')[k].textContent])];
  // Moves onto the point (east, north, height), lets the next frame read what lies there (one
  // frame, far short of the 400 ms the card once waited for) and reads the card.
  const over=async(east,north,height)=>{const at=project(east,north,height);move(at.x,at.y);await sleep(60);return {card:read(),at:[at.x,at.y]};};
  // The pixels drawn in the outline's line colour.
  const outlined=()=>{draw();const data=new Uint8Array(canvas.width*canvas.height*4);context.readPixels(0,0,canvas.width,canvas.height,context.RGBA,context.UNSIGNED_BYTE,data);
   let n=0;for(let i=0;i<data.length;i+=4)if(Math.abs(data[i]-__R__)<=3&&Math.abs(data[i+1]-__G__)<=3&&Math.abs(data[i+2]-__B__)<=3)n++;return n;};
  result.rest=typeof SceneHover.REST_MS;
  result.before=outlined();
  const meaning=()=>card.querySelector('p.meaning')?.textContent??null;
  const body=await over(__FIRST__,0,__DEPTH__);result.body=body.card;result.meaning=meaning();result.hovered=[hoveredBody,outlined()];
  // The card follows the pointer at once, before the next frame reads.
  const left=parseFloat(card.style.left);move(body.at[0]+3,body.at[1]);result.followed=parseFloat(card.style.left)-left;
  // The status bar reads the point under the pointer in the same frame: the ground over the
  // body, nearest the eye, which the card looks through.
  await sleep(60);result.status=document.querySelector('#coords .value')?.textContent??null;
  // The body's details open: its outline is the full weight, the hover's lighter.
  inspector.inspect('body:0');panels.show(null);hoveredBody=null;result.selected=outlined();document.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape',bubbles:true}));
  // Moving onto nothing hides the card and the outline at the next frame; a press hides it.
  result.empty=(await over(__FIRST__+__SPACING__/2,300,0)).card;result.after=[hoveredBody,outlined()];
  await over(__FIRST__,0,__DEPTH__);window.dispatchEvent(new PointerEvent('pointerdown',{bubbles:true}));result.pressed=read();
  // A hole.
  result.hole=(await over(600,200,-60)).card;
  // A panel over the point: no card.
  panels.show('details');draw();const covered=document.getElementById('dock').getBoundingClientRect(),seen=project(__FIRST__,0,__DEPTH__);
  // The body carried under the panel, where it is still picked.
  camera.pan(covered.left+120-seen.x,covered.top+20-seen.y,canvas.clientHeight,displayed(__FIRST__,0,__DEPTH__));draw();await still();
  const under=project(__FIRST__,0,__DEPTH__);result.underPanel=[under.x>covered.left&&under.x<covered.right&&under.y>covered.top&&under.y<covered.bottom,inspector.pick(under.x,under.y)?.key];
  move(under.x,under.y);await sleep(60);result.covered=read();panels.show(null);
  // Looking east along the row of bodies, level with them: every body lies under the pointer.
  camera.orient(Math.PI/2,1.5707);camera.frame([__FIRST__-O[0],0-O[1],(__DEPTH__-O[2])*vexag],300);draw();await still();
  const row=await over(__FIRST__,0,__DEPTH__),listed=()=>[...card.querySelectorAll('ol.under li')].map(li=>[li.textContent,li.hasAttribute('aria-current')]);
  result.stack={title:row.card&&row.card[0],listed:listed(),hint:card.querySelector('small.hint')?.textContent,hovered:hoveredBody};
  const key=(name,shift=false)=>window.dispatchEvent(new KeyboardEvent('keydown',{key:name,shiftKey:shift,bubbles:true,cancelable:true}));
  key('d');result.stepped={title:read()?.[0],hovered:hoveredBody,current:listed().findIndex(([,on])=>on)};
  key('d');key('D',true);result.back={title:read()?.[0],hovered:hoveredBody};
  // A click on the point opens the one highlighted, not the nearest.
  key('d');canvas.dispatchEvent(new MouseEvent('click',{bubbles:true,clientX:row.at[0],clientY:row.at[1]}));
  result.opened=document.getElementById('feature-inspector').dataset.feature;
  // Another key hides the card.
  await over(__FIRST__,0,__DEPTH__);key('x');result.otherKey=read();
  // In Mongolian.
  document.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape',bubbles:true}));camera.orient(0,0);document.getElementById('view-reset').click();draw();await still();
  SceneI18n.set('mn');result.mongolian=(await over(__FIRST__,0,__DEPTH__)).card;result.mongolianMeaning=meaning();
 }catch(e){result.error=String(e&&e.stack||e);}
 const out=document.createElement('pre');out.id='hover-result';out.textContent=JSON.stringify(result);document.body.append(out);
},500));
"""
for name, value in (("FIRST", FIRST), ("DEPTH", DEPTH), ("SPACING", SPACING)):
    CHECKS = CHECKS.replace(f"__{name}__", str(value))
for name, value in zip("RGB", OUTLINE_RGB, strict=True):
    CHECKS = CHECKS.replace(f"__{name}__", str(value))


def test_a_card_names_what_lies_under_the_pointer_at_once(tmp_path):
    browser = require_browser("the hover cards")
    page = before_first_draw(render_scene_html(_view()), CHECKS)
    result = browser_result(
        browser, tmp_path, page, "hover-result", window="1400,900", budget_ms=20000, timeout=150
    )
    assert "error" not in result, result["error"]
    # No rest: the card is read at the next frame.
    assert result["rest"] == "undefined"
    # A deposit body's card holds the first two of its details' essentials.
    assert result["body"] == [
        "#1 B0",
        "Deposit-hypothesis body",
        [
            ["Leading deposit model", "Porphyry Cu-Mo(-Au) stockwork, 70 % of the weight among the 2 models scored"],
            ["Barren ground", "25 % of the weight among the 2 models scored"],
        ],
    ]  # fmt: skip
    # Under them, what a deposit-hypothesis body is, in the glossary's words.
    from mining_pipeline.products.glossary import load

    assert result["meaning"] == load()["anomaly_body"].what.en
    assert result["mongolianMeaning"] == load()["anomaly_body"].what.mn
    assert result["followed"] == 3
    assert result["status"] == "Terrain", result["status"]
    # The body under the pointer is outlined, more lightly than when its details are open, and
    # nothing is outlined before or after.
    hovered, light = result["hovered"]
    assert hovered == "body:0" and result["before"] == 0, result
    assert 0 < light < result["selected"], result
    assert result["empty"] is None and result["after"] == [None, 0], result
    assert result["pressed"] is None
    assert result["hole"] == [
        "ZHDH2601",
        "Historical drill hole",
        [["Depth", "150 m"], ["Area", "East"]],
    ]
    assert result["underPanel"] == [True, "body:0"] and result["covered"] is None
    # The bodies in a row along the ray, nearest first, the nearest highlighted.
    stack = result["stack"]
    assert stack["title"] == "#1 B0" and stack["hovered"] == "body:0", stack
    assert [name for name, _ in stack["listed"]][:3] == [
        "#1 B0 · Deposit-hypothesis body",
        "#2 B1 · Deposit-hypothesis body",
        "#3 B2 · Deposit-hypothesis body",
    ], stack
    assert [on for _, on in stack["listed"]] == [True] + [False] * (len(stack["listed"]) - 1)
    assert len(stack["listed"]) == 7, stack
    assert stack["hint"] == "Under the pointer, nearest first: 1 / 7. D: next, Shift+D: back"
    assert result["stepped"] == {"title": "#2 B1", "hovered": "body:1", "current": 1}
    assert result["back"] == {"title": "#2 B1", "hovered": "body:1"}
    assert result["opened"] == "body:2"
    assert result["otherKey"] is None
    title, kind, rows = result["mongolian"]
    assert title == "#1 B0" and kind == "Ордын таамаглалын биет"
    assert rows == [
        [
            "Тэргүүлэх ордын загвар",
            "Порфирын Cu-Mo(-Au) штокверк, үнэлсэн 2 загварын нийт жингийн 70 %",
        ],
        ["Хүдэржилтгүй чулуулаг", "үнэлсэн 2 загварын нийт жингийн 25 %"],
    ]
