"""A link to the 3-D view as it is: the page's address records the camera, the vertical
exaggeration, the language, the panel open and the layers shown, follows the view without adding
to the browser's history, and opens another page on the same view, from disk as from a web site;
a layer the page does not hold is ignored, as are the ground image and its opacity an address
written before 9 December 2026 records (the view lays no image on its ground since); Copy link
copies it."""

from __future__ import annotations

import json

from mining_pipeline.products.scene_browser import render_scene_html
from tests.helpers.browser import (
    before_first_draw,
    browser_result,
    require_browser,
    require_node,
    run_product_script,
)


def _view() -> dict:
    """Two shells drawn from their cells, shown when the page opens, and IP lines that open
    hidden, over flat ground."""

    from mining_pipeline.products.scene_compose import cell_record
    from tests.test_scene_opening import _licence, _terrain

    scene = _licence()
    _terrain(scene)
    base = {key: value for key, value in scene["bodies"][0].items() if key not in ("vertices", "faces")}  # fmt: skip
    scene["bodies"] = [
        {**base, "name": f"Body {k}", "node_id": f"shell:{k}", "visible_default": True,
         "cell_mask": cell_record([[-450.0 + 500 * k + 25 * i, 0.0, -100.0] for i in range(3)], 25.0)}
        for k in range(2)
    ]  # fmt: skip
    scene["overlays"] = [
        {"name": "IP lines", "category": "ip", "label_role": "line", "visible_default": False,
         "classes": [{"key": "line", "colour": [0.6, 0.4, 0.9], "label": "IP line", "count": 1}],
         "rings": [{"pts": [[-800.0, -300.0], [-800.0, 300.0]], "cls": "line", "label": "L-04"}]},
    ]  # fmt: skip
    return scene


def test_a_link_records_a_view_and_reads_back_only_what_it_can(tmp_path):
    node = require_node("the link's record")
    checks = """
const state={pose:{pivot:[652000.04,4851000.96,1210.3],yaw:0.61234567,pitch:1.2,distance:850.123456,shift:[0.1,-0.25]},vexag:2,language:'mn',panel:null,on:[SceneLink.tag('a'),SceneLink.tag('b')],off:[SceneLink.tag('c')]};
const hash=SceneLink.encode(state),back=SceneLink.decode(hash);
console.log(JSON.stringify({hash,back,tag:[SceneLink.tag('b|run target'),SceneLink.tag('b|run target')],
 version:SceneLink.decode('#v=9&x=2'),bad:SceneLink.decode('#v=1&x=9&l=fr&p=sideways&c=1,2&g=NOT!&o=3&on=ok1,BAD!,zz&off=%E0%A4%A'),
 empty:SceneLink.decode('')}));
"""
    result = run_product_script(node, tmp_path, "viewer/scene_link.js", checks)
    found = json.loads(result.stdout.strip().splitlines()[-1])
    assert found["hash"].startswith("#v=1&c=652000,4851001,1210.3,0.6123,1.2,850.123,0.1,-0.25&")
    assert "&x=2&l=mn&p=none&on=" in found["hash"]
    assert "&g=" not in found["hash"] and "&o=" not in found["hash"]
    back = found["back"]
    assert back["vexag"] == 2 and back["language"] == "mn" and back["panel"] is None
    assert "drape" not in back and "opacity" not in back
    assert back["pose"]["pivot"] == [652000, 4851001, 1210.3] and back["pose"]["shift"] == [
        0.1,
        -0.25,
    ]
    assert len(back["on"]) == 2 and len(back["off"]) == 1
    # A tag is the same for the same layer, on any page.
    assert found["tag"][0] == found["tag"][1]
    # Another version is no link this page reads; a field out of its range is left out, and an
    # older address's ground image and opacity (g, o) are no fields of the record.
    assert found["version"] is None
    assert found["bad"] == {"on": ["ok1", "zz"], "off": []}
    assert found["empty"] is None


SENDER = r"""
window.addEventListener('load',()=>setTimeout(async()=>{
 const result={};
 const sleep=ms=>new Promise(resolve=>setTimeout(resolve,ms));
 try{
  const historyLength=history.length;
  // The reader turns and closes in, doubles the exaggeration, reads it in Mongolian, opens the
  // legend, hides the first shell and shows the IP lines.
  camera.rotate(80,-30);camera.zoom(-400);draw();
  const vex=document.getElementById('vex');vex.value='2';vex.dispatchEvent(new Event('input'));
  SceneI18n.set('mn');document.querySelector('[data-panel=legend]').click();
  for(const selector of ['input[data-i="0"]','input[data-ov="0"]']){const tick=document.querySelector(selector);tick.checked=!tick.checked;tick.dispatchEvent(new Event('change'));}
  await sleep(900);
  const t=camera.target;
  result.pose=[t[0]+O[0],t[1]+O[1],t[2]/vexag+O[2],camera.yaw,camera.pitch,camera.distance,...camera.shift];
  result.hash=location.hash;result.history=history.length-historyLength;
  // Copy link puts the page's address on the clipboard and says so.
  let copied=null;Object.defineProperty(navigator,'clipboard',{value:{writeText:text=>{copied=text;return Promise.resolve();}},configurable:true});
  document.getElementById('copy-link').click();await sleep(50);
  result.copied=[copied===location.href,document.querySelector('#toasts .toast-message').textContent,document.getElementById('copy-link').getAttribute('aria-label')];
 }catch(e){result.error=String(e&&e.stack||e);}
 const out=document.createElement('pre');out.id='link-result';out.textContent=JSON.stringify(result);document.body.append(out);
},500));
"""

RECEIVER = r"""
window.addEventListener('load',()=>setTimeout(async()=>{
 const result={};
 try{
  const t=camera.target;
  result.pose=[t[0]+O[0],t[1]+O[1],t[2]/vexag+O[2],camera.yaw,camera.pitch,camera.distance,...camera.shift];
  result.view=[vexag,SceneI18n.language,panels.open,visible[0],visible[1],overlayVisible[0],document.querySelector('input[data-i="1"]').checked,document.querySelector('input[data-ov="0"]').checked];
  result.hash=location.hash;
 }catch(e){result.error=String(e&&e.stack||e);}
 const out=document.createElement('pre');out.id='link-result';out.textContent=JSON.stringify(result);document.body.append(out);
},500));
"""


def test_a_link_opens_another_page_on_the_same_view(tmp_path):
    browser = require_browser("a link to the view")
    scene = _view()
    (tmp_path / "sender").mkdir()
    sent = browser_result(
        browser,
        tmp_path / "sender",
        before_first_draw(render_scene_html(scene), SENDER),
        "link-result",
        window="1400,900",
        budget_ms=8000,
        timeout=120,
    )
    assert "error" not in sent, sent["error"]
    # The address followed the view, replacing itself rather than adding to the history.
    assert sent["history"] == 0
    hash_ = sent["hash"]
    assert hash_.startswith("#v=1&c=") and "&x=2&l=mn&p=legend&" in hash_
    assert "&g=" not in hash_ and "&o=" not in hash_
    assert "&on=" in hash_ and "&off=" in hash_
    assert sent["copied"] == [True, "Холбоосыг хуулсан", "Энэ харагдацын холбоосыг хуулах"]
    # A page built later, with a layer added before the others: its layers shown as the link
    # records them, the new one as the page opens it, its place in the page not counted.
    later = _view()
    later["bodies"].insert(0, {**later["bodies"][0], "name": "Added", "node_id": "shell:added"})
    folder = tmp_path / "receiver"
    folder.mkdir()
    page = folder / "view.html"
    received = browser_result(
        browser,
        folder,
        before_first_draw(render_scene_html(later), RECEIVER),
        "link-result",
        window="1400,900",
        budget_ms=8000,
        timeout=120,
        path=page,
        url=page.as_uri() + hash_,
        language=None,
    )
    assert "error" not in received, received["error"]
    got, wanted = received["pose"], sent["pose"]
    # The pivot to the decimetre, the angles and the lens shift to 1e-4, the distance to six
    # significant figures.
    assert all(abs(got[k] - wanted[k]) <= 0.06 for k in range(3)), (got, wanted)
    assert all(abs(got[k] - wanted[k]) <= 6e-5 for k in (3, 4, 6, 7)), (got, wanted)
    assert abs(got[5] - wanted[5]) <= 1e-5 * wanted[5], (got, wanted)
    # The added shell opens shown; the shell the sender hid is hidden; the IP lines are shown.
    assert received["view"] == [2, "mn", "legend", True, False, True, False, True]
    # The same link to the page a web server sends, as the site sends a view.
    from mining_pipeline.engine.publication.headless import served

    with served(folder) as site:
        served = browser_result(
            browser,
            folder,
            before_first_draw(render_scene_html(later), RECEIVER),
            "link-result",
            window="1400,900",
            budget_ms=8000,
            timeout=120,
            path=page,
            url=f"{site}/view.html{hash_}",
            language=None,
        )
    assert "error" not in served, served["error"]
    assert served["view"] == received["view"] and served["hash"] == hash_
