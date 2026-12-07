"""What the 3-D view says back to the reader (the owner's decisions of 4 December 2026): a toast
in Blueprint's manner when a snapshot is saved or a link copied, at most three at once, each with
a close button; a dialog of the keyboard's shortcuts on ?, the keys the page answers grouped by
where they work; and a spinner on each row of the layer tree whose layer is still loading, its
name in the danger colour where it could not be loaded; in English and in Mongolian."""

from __future__ import annotations

from mining_pipeline.products.scene_browser import render_scene_html
from tests.helpers.browser import before_first_draw, browser_result, require_browser
from tests.test_scene_colour_bars import colour_bar_view

CHECKS = r"""
window.addEventListener('load',()=>setTimeout(async()=>{
 const result={};
 const sleep=ms=>new Promise(resolve=>setTimeout(resolve,ms));
 try{
  let saved=0;HTMLAnchorElement.prototype.click=function(){if(this.download)saved++;};
  Object.defineProperty(navigator,'clipboard',{value:{writeText:()=>Promise.resolve()},configurable:true});
  const toasts=()=>[...document.querySelectorAll('#toasts .toast')].map(t=>[t.querySelector(':scope>scene-icon').getAttribute('name'),t.querySelector('.toast-message').textContent,t.querySelector('button').getAttribute('aria-label')]);
  // A snapshot saved and a link copied: a toast each, the newest on top, in a live region.
  document.getElementById('tool-snapshot').click();for(let k=0;k<100&&!saved;k++)await sleep(20);
  document.getElementById('copy-link').click();await sleep(50);
  const host=document.getElementById('toasts'),toast=host.querySelector('.toast'),style=getComputedStyle(toast);
  result.toasts=[saved,toasts(),host.getAttribute('role'),host.getAttribute('aria-live'),style.backgroundColor,style.borderRadius];
  const box=toast.getBoundingClientRect();result.place=[Math.round(box.left+box.width/2-innerWidth/2),Math.round(box.top)];
  // No more than three at once; a close button takes one away.
  for(let k=0;k<3;k++){document.getElementById('copy-link').click();await sleep(30);}
  result.most=host.children.length;host.querySelector('.toast button').click();result.fewer=host.children.length;
  // ? opens the shortcuts: each group and each key beside what it does.
  window.dispatchEvent(new KeyboardEvent('keydown',{key:'?',bubbles:true}));
  const dialog=document.getElementById('shortcuts');
  const read=()=>[dialog.open,dialog.querySelector('h2').textContent,[...dialog.querySelectorAll('.grp')].map(g=>g.textContent),
   [...dialog.querySelectorAll('.hotkey')].slice(0,4).map(h=>[h.querySelector('span').textContent,[...h.querySelectorAll('kbd')].map(k=>k.textContent)]),dialog.querySelectorAll('.hotkey').length];
  result.shortcuts=read();
  const cap=getComputedStyle(dialog.querySelector('kbd'));result.cap=[cap.minWidth,cap.height,cap.backgroundColor];
  dialog.querySelector('#shortcuts-close').click();result.closed=dialog.open;
  // A typed ? in a box is the box's.
  const filter=document.getElementById('layer-filter');filter.focus();filter.dispatchEvent(new KeyboardEvent('keydown',{key:'?',bubbles:true}));result.typed=dialog.open;filter.blur();
  // A row of the tree whose layer is loading: a spinner after its name; could not be loaded: its
  // name in the danger colour; loaded: as before.
  panels.show('layers');for(const details of document.querySelectorAll('#hud details'))details.open=true;
  const row=document.querySelector('#hud input[data-i="9"]').closest('.layer-row'),label=row.querySelector('label');
  const mark=()=>[row.dataset.load??null,row.getAttribute('aria-busy'),getComputedStyle(label,'::after').animationName,getComputedStyle(label).color];
  // The engine says the layer is loading, could not be loaded, or is loaded.
  const state=three.state;let faked=null;three.state=key=>key==='body:9'&&faked?faked:state(key);
  const fake=held=>{faked=held;draw();};
  fake('loading');result.loading=[...mark(),document.getElementById('layer-status').textContent];
  fake('error');result.failed=mark();
  fake(null);result.loaded=mark();
  // The mark follows the tree when it is built again, as a change of language builds it.
  fake('loading');
  // In Mongolian.
  SceneI18n.set('mn');await sleep(50);
  result.mongolianRow=document.querySelector('#hud input[data-i="9"]').closest('.layer-row').dataset.load??null;
  fake(null);three.state=state;
  document.getElementById('tool-snapshot').click();for(let k=0;k<100&&saved<2;k++)await sleep(20);
  window.dispatchEvent(new KeyboardEvent('keydown',{key:'?',bubbles:true}));
  result.mongolian=[toasts()[0],read().slice(1,4)];
 }catch(e){result.error=String(e&&e.stack||e);}
 const out=document.createElement('pre');out.id='feedback-result';out.textContent=JSON.stringify(result);document.body.append(out);
},500));
"""


def test_the_view_says_what_it_did_lists_its_keys_and_marks_the_layers_loading(tmp_path):
    browser = require_browser("the view's feedback")
    page = before_first_draw(render_scene_html(colour_bar_view()), CHECKS)
    result = browser_result(
        browser,
        tmp_path,
        page,
        "feedback-result",
        window="1400,900",
        budget_ms=10000,
        timeout=120,
    )
    assert "error" not in result, (result.get("error"), result)
    # A snapshot saved, then a link copied: a toast each in Blueprint's dark gray 3, the newest
    # on top, in a live region, centred under the toolbar.
    assert result["toasts"] == [
        1,
        [["tick-circle", "Link copied", "Close"], ["camera", "Snapshot saved", "Close"]],
        "status",
        "polite",
        "rgb(47, 52, 60)",
        "4px",
    ]
    assert result["place"][0] == 0 and result["place"][1] >= 40
    assert result["most"] == 3 and result["fewer"] == 2
    # ? lists the keys by where they work, each a key cap beside what it does; a ? typed in a
    # box is the box's.
    is_open, title, groups, first, count = result["shortcuts"]
    assert [is_open, title, count] == [True, "Keyboard shortcuts", 18]
    assert groups == [
        "Anywhere in the view",
        "The strip of panels",
        "The layer tree",
        "The search box",
        "The legend",
    ]
    assert first == [
        ["Show the keyboard shortcuts", ["?"]],
        ["Show or hide the panel", ["H"]],
        ["Back to the opening view", ["R"]],
        ["Close the details, the menu or the isolation, or clear the measured points", ["Esc"]],
    ]
    assert result["cap"] == ["24px", "24px", "rgb(47, 52, 60)"]
    assert result["closed"] is False and result["typed"] is False
    # A row loading shows a spinner and is busy; one that failed is in the danger colour; one
    # loaded is as before; the mark follows the tree built again in another language.
    text = "rgb(246, 247, 249)"
    assert result["loading"] == [
        "loading",
        "true",
        "layer-spin",
        text,
        "Loading the layers switched on…",
    ]
    assert result["failed"] == ["error", None, "none", "rgb(250, 153, 156)"]
    assert result["loaded"] == [None, None, "none", text]
    assert result["mongolianRow"] == "loading"
    toast, (title, groups, first) = result["mongolian"]
    assert toast == ["camera", "Зургийг хадгалсан", "Хаах"]
    assert title == "Гарын товчлол"
    assert groups == [
        "Харагдацын хаана ч",
        "Самбаруудын зурвас",
        "Давхаргын мод",
        "Хайлтын нүд",
        "Тэмдэглэгээ",
    ]
    assert first[1] == ["Самбарыг харуулах эсвэл нуух", ["H"]]
