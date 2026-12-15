"""The guide of the 3-D view: on a reader's first open three cards, one after the other, tell
anomaly bodies from model shells and drill holes, say what the colour and the glow mean, and how
to read the support ratio and the weights in the JORC Code's terms; the frame takes no focus; closing
it at any card or finishing it is remembered, so it does not open by itself again, while the
keyboard shortcuts' dialog and About open it again at its first card; where the browser refuses
its storage it opens each time; in English and in Mongolian; a drill hole's own view has none."""

from __future__ import annotations

from mining_pipeline.products.scene_browser import render_scene_html
from tests.helpers.browser import before_first_draw, browser_result, require_browser
from tests.test_scene_search import _view

CHECKS = r"""
window.addEventListener('load',()=>setTimeout(()=>{
 const result={};
 try{
  const frame=document.getElementById('guide');
  const card=()=>frame.hidden?null:[frame.querySelector('h2').textContent,frame.querySelector('.guide-step').textContent,
   [...frame.querySelectorAll('dt')].map(dt=>dt.textContent),[...frame.querySelectorAll('.guide-footer button')].map(b=>b.textContent)];
  const press=id=>document.getElementById(id).click();
  result.stored=localStorage.getItem(SceneGuide.KEY);
  result.first=[card(),frame.getAttribute('role'),frame.getAttribute('aria-modal'),frame.getAttribute('aria-labelledby'),frame.contains(document.activeElement),document.getElementById('guide-close').getAttribute('aria-label')];
  // While it shows, the labels are placed clear of it, as of a panel.
  const clear=()=>{const host=canvas.getBoundingClientRect(),box=frame.getBoundingClientRect();
   return [labelObstacles().length,labelObstacles().some(o=>o.x1-o.x0===box.width&&o.y0===box.top-host.top&&o.x0===box.left-host.left)];};
  result.obstacle=clear();
  press('guide-next');result.second=card();
  result.glow=[...frame.querySelectorAll('dd')].at(-1).textContent;
  press('guide-next');result.third=card();
  result.third.push([...frame.querySelectorAll('dd')].map(dd=>dd.textContent));
  press('guide-back');result.back=card()[0];
  SceneI18n.set('mn');result.mn=card();SceneI18n.set('en');
  press('guide-next');press('guide-done');result.done=[card(),localStorage.getItem(SceneGuide.KEY),clear()];
  // Seen: a view opened again leaves it closed.
  const again=document.createElement('section');again.hidden=true;document.body.append(again);
  result.again=SceneGuide.install({frame:again}).open;
  // The keyboard shortcuts' dialog opens it again at its first card, and closes itself.
  openShortcuts();const shortcuts=document.getElementById('shortcuts');
  result.fromShortcuts=[document.getElementById('shortcuts-guide').textContent];
  press('shortcuts-guide');result.fromShortcuts.push(shortcuts.open,card()&&card()[1]);
  // Esc within it closes it, and goes no further than it.
  press('guide-next');document.getElementById('guide-next').focus();
  let reached=false;const heard=()=>{reached=true;};window.addEventListener('keydown',heard);
  document.getElementById('guide-next').dispatchEvent(new KeyboardEvent('keydown',{key:'Escape',bubbles:true}));
  window.removeEventListener('keydown',heard);result.escaped=[card(),reached];
  // About opens it too.
  document.getElementById('about-open').click();press('about-guide');result.fromAbout=[document.getElementById('about').open,card()&&card()[0]];
  press('guide-close');result.closed=card();
  // Where the browser refuses its storage, it opens.
  const refused=document.createElement('section');refused.hidden=true;document.body.append(refused);
  const getItem=Storage.prototype.getItem;Storage.prototype.getItem=()=>{throw new Error('refused');};
  try{result.refused=SceneGuide.install({frame:refused}).open;}finally{Storage.prototype.getItem=getItem;}
 }catch(error){result.error=String(error.stack||error);}
 const out=document.createElement('pre');out.id='guide-result';out.textContent=JSON.stringify(result);document.body.append(out);
},50));
"""

LOCAL = r"""
window.addEventListener('load',()=>setTimeout(()=>{
 const out=document.createElement('pre');out.id='guide-result';
 out.textContent=JSON.stringify({hidden:document.getElementById('guide').hidden,offered:!!document.getElementById('shortcuts-guide')});
 document.body.append(out);
},50));
"""


def test_the_guide_opens_once_and_again_on_request(tmp_path):
    browser = require_browser("the guide")
    page = before_first_draw(render_scene_html(_view()), CHECKS)
    result = browser_result(browser, tmp_path, page, "guide-result", window="1400,900", guide=True)
    assert "error" not in result, result["error"]
    assert result["stored"] is None
    # The first card opens by itself beside the scene, not modal, taking no focus.
    assert result["first"] == [
        [
            "What the view shows",
            "1 of 3",
            ["Anomaly bodies", "Model shells", "Drill holes", "Pointer"],
            ["Next"],
        ],
        "dialog",
        "false",
        "guide-title",
        False,
        "Close the guide",
    ]
    assert result["second"] == [
        "What the colour and the glow mean",
        "2 of 3",
        ["Anomaly bodies", "Model shells", "Glow"],
        ["Back", "Next"],
    ]
    assert result["glow"].startswith(
        "A body glows white as strongly as its leading deposit model's weighted support ratio against "
        "barren ground: none below 3,"
    )
    title, step, terms, buttons, said = result["third"]
    assert [title, step, terms, buttons] == [
        "How to read the scores",
        "3 of 3",
        ["Support ratio", "Weights", "Exploration results"],
        ["Back", "Done"],
    ]
    # The JORC Code's terms: an anomaly is not mineralisation, a score is no chance of a deposit.
    assert said[2] == (
        "Under the JORC Code these are exploration results: a geophysical anomaly is not "
        "mineralisation, a body is not a deposit, and no score here is a chance that a deposit "
        "exists."
    )
    assert "not a calibrated chance" in said[1]
    assert result["back"] == "What the colour and the glow mean"
    assert result["mn"] == [
        "Өнгө ба гэрэлтэлт юуг илэрхийлэх вэ",
        "3-ээс 2",
        ["Гажлын биетүүд", "Загварын бүрхүүлүүд", "Гэрэлтэлт"],
        ["Буцах", "Дараах"],
    ]
    obstacles, kept_off = result["obstacle"]
    assert kept_off, result["obstacle"]
    # Finished, it is remembered, no longer keeps the labels off, and does not open again by itself.
    assert result["done"][:2] == [None, "seen"] and result["done"][2][0] == obstacles - 1
    assert result["again"] is False
    assert result["fromShortcuts"] == ["Show the guide", False, "1 of 3"]
    assert result["escaped"] == [None, False]
    assert result["fromAbout"] == [False, "What the view shows"]
    assert result["closed"] is None
    assert result["refused"] is True


def test_a_drill_holes_own_view_has_no_guide(tmp_path):
    from tests.test_drill_browser_style import _local_scene

    browser = require_browser("the guide")
    page = before_first_draw(render_scene_html(_local_scene()), LOCAL)
    result = browser_result(browser, tmp_path, page, "guide-result", guide=True)
    assert result == {"hidden": True, "offered": False}
