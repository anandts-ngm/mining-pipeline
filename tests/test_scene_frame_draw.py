"""The view is drawn once a frame however many changes come within it: a drag and a turn of the
wheel move the camera exactly as far as when each move was drawn as it came, a press or a click
first draws the frame waiting, a view at rest is not drawn again, and a turn moves the labels
rather than writing them afresh."""

from __future__ import annotations

from mining_pipeline.products.scene_browser import render_scene_html
from tests.helpers.browser import before_first_draw, browser_result, require_browser
from tests.test_scene_solid_pieces import _pieces_view

FRAMES = r"""
window.addEventListener('load',()=>setTimeout(async()=>{
 const result={};
 const sleep=ms=>new Promise(next=>setTimeout(next,ms));
 const settled=()=>new Promise(next=>{const wait=()=>{draw();if(three.pending()!==0){setTimeout(wait,20);return;}next();};wait();});
 try{
  await settled();
  const rect=canvas.getBoundingClientRect(),x=rect.left+rect.width/2,y=rect.top+rect.height/2;
  const pointer=(type,k)=>(type==='pointerdown'?canvas:window).dispatchEvent(new PointerEvent(type,{pointerId:3,button:0,buttons:1,clientX:x+11*k,clientY:y+4*k,bubbles:true}));
  const wheel=()=>canvas.dispatchEvent(new WheelEvent('wheel',{deltaY:-60,deltaMode:0,clientX:x+30,clientY:y-20,cancelable:true,bubbles:true}));
  // A drag of eight moves and a turn of the wheel of six steps, each step drawn as it comes
  // (``each``) or left to the frames.
  const gesture=each=>{const drawn=each?()=>draw():()=>{};const before=sceneRevision;
   pointer('pointerdown',0);for(let k=1;k<=8;k++){pointer('pointermove',k);drawn();}pointer('pointerup',8);
   for(let k=0;k<6;k++){wheel();drawn();}return before;};
  const start=async()=>{document.getElementById('view-reset').click();draw();await sleep(400);};
  await start();gesture(true);await sleep(60);result.each=Array.from(camera.view());
  await start();const before=gesture(false);result.withinFrame=sceneRevision-before;
  await sleep(60);result.framed=Array.from(camera.view());result.afterFrame=sceneRevision-before;
  // At rest it is drawn once more at full sharpness, and then not again.
  await sleep(400);const rested=sceneRevision;await sleep(400);result.idle=sceneRevision-rested;
  // A turn moves the labels drawn before it: the same elements, with the markup a page drawing
  // them afresh writes.
  const host=document.getElementById('labels'),names=()=>[...host.children].filter(label=>label.tagName==='DIV');
  draw();const earlier=names();camera.rotate(12,4);draw();const moved=host.innerHTML,after=names();
  // Each label that says and opens what one drawn before it did, without its place.
  const markup=label=>{const copy=label.cloneNode(true);copy.removeAttribute('style');return copy.outerHTML;},pool=earlier.map(markup);
  const again=after.filter(label=>{const k=pool.indexOf(markup(label));if(k<0)return false;pool.splice(k,1);return true;}).length;
  result.labels=[again,after.filter(label=>earlier.includes(label)).length];
  labelElements=new Map();host.replaceChildren();draw();
  result.afresh=[host.innerHTML===moved,[...host.children].filter(label=>after.includes(label)).length];
  // A change waiting for its frame is drawn before a press or a click reads the view.
  camera.rotate(25,0);requestDraw();const waiting=sceneRevision;
  document.body.dispatchEvent(new MouseEvent('click',{bubbles:true}));result.click=sceneRevision-waiting;
  await sleep(60);result.clickThenFrame=sceneRevision-waiting;
  result.glError=canvas.getContext('webgl2').getError();
 }catch(e){result.error=String(e&&e.stack||e);}
 const out=document.createElement('pre');out.id='frames-result';out.textContent=JSON.stringify(result);document.body.append(out);
},300));
"""


def test_changes_within_a_frame_are_drawn_once_and_lose_nothing(tmp_path) -> None:
    browser = require_browser("one drawing a frame")
    page = before_first_draw(render_scene_html(_pieces_view()), FRAMES)
    result = browser_result(browser, tmp_path, page, "frames-result", budget_ms=12000, timeout=150)
    assert "error" not in result, result["error"]
    assert result["glError"] == 0, result
    # The camera ends where it ended when every move and step was drawn as it came.
    assert result["framed"] == result["each"], result
    # The release drew the drag's last frame; the wheel's six steps are drawn in one frame.
    assert result["withinFrame"] == 1 and result["afterFrame"] == 2, result
    assert result["idle"] == 0, result
    again, kept = result["labels"]
    assert again > 3 and kept == again, result
    assert result["afresh"] == [True, 0], result
    # The click drew the frame waiting, and no frame was drawn again for it.
    assert result["click"] == 1 and result["clickThenFrame"] == 1, result
