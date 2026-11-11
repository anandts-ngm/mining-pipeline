"""The licence switcher of a 3-D view a web site serves: an arrow at the licence's name opens the
site's licences, read from the manifest the site command writes; a view opened from disk, or
from a server without a manifest, shows no arrow."""

from __future__ import annotations

import json
from pathlib import Path

from mining_pipeline.engine.publication.web_site import LicenceState, WebSite, site_front
from mining_pipeline.products.scene_browser import render_scene_html
from tests.helpers.browser import (
    SRC_PRODUCTS,
    before_first_draw,
    browser_result,
    require_browser,
    require_node,
    run_node,
)
from tests.helpers.scenes import _scene

NKH_MN = "Нүдэнгийн хар"
NU_MN = "Нэргүй өндөр"


def _manifest() -> dict:
    """Two licences as the site command lists them."""

    site = WebSite(
        name="mining.example",
        url="http://mining.example/",
        server="web01",
        user="publisher",
        root="/srv/mining-view",
        default_licence="nudengiin-khar",
    )
    shown = {
        "nudengiin-khar": LicenceState(
            "20261111T010000Z_nkh-scene-r1",
            record={"names": {"en": "Nudengiin Khar", "mn": NKH_MN}, "run_id": "nkh-scene-r1"},
        ),
        "nergui-undur": LicenceState(
            "20261111T020000Z_nu-scene-r1",
            record={"names": {"en": "Nergui Undur", "mn": NU_MN}, "run_id": "nu-scene-r1"},
        ),
    }
    return site_front(site, shown).manifest


def test_a_page_reads_its_sites_licences_and_knows_its_own(tmp_path):
    node = require_node("the licence switcher's manifest reading")
    checks = f"""
const assert=require('node:assert/strict');
const manifest={json.dumps(_manifest(), ensure_ascii=False)};
let finished=false;process.on('exit',code=>{{if(!code&&!finished){{console.error('The checks stopped before their end');process.exitCode=1;}}}});
const served=(body,ok=true)=>{{const asked=[];const fetcher=(url,init)=>{{asked.push([url,init]);
 return body instanceof Error?Promise.reject(body):Promise.resolve({{ok,json:()=>typeof body==='string'?Promise.reject(new SyntaxError(body)):Promise.resolve(body)}});}};fetcher.asked=asked;return fetcher;}};
(async()=>{{
 // A page no web server sent asks for nothing.
 for(const page of ['file:///C:/delivery/View.html','about:blank','not a url']){{
  assert.equal(SceneSite.manifestUrl(page),null);const fetcher=served(manifest);
  assert.deepEqual(await SceneSite.load(page,fetcher),[]);assert.equal(fetcher.asked.length,0);}}
 assert.equal(SceneSite.manifestUrl('https://mining.example/nudengiin-khar/index.html?x=1#y'),'https://mining.example/site.json');
 // The page's licence is the one whose path holds it, listed in the manifest's order.
 const fetcher=served(manifest);
 const found=await SceneSite.load('http://mining.example/nudengiin-khar/',fetcher);
 assert.equal(fetcher.asked[0][0],'http://mining.example/site.json');
 assert.equal(fetcher.asked[0][1].cache,'no-cache');
 assert.deepEqual(found,[
  {{licence:'nergui-undur',href:'http://mining.example/nergui-undur/',names:{{en:'Nergui Undur',mn:'{NU_MN}'}},current:false}},
  {{licence:'nudengiin-khar',href:'http://mining.example/nudengiin-khar/',names:{{en:'Nudengiin Khar',mn:'{NKH_MN}'}},current:true}}]);
 const at='http://mining.example/site.json';
 assert.deepEqual(SceneSite.licences(manifest,at,'http://mining.example/nergui-undur/index.html').map(item=>item.current),[true,false]);
 // A page at another address still lists the site's licences, none of them its own.
 assert.deepEqual(SceneSite.licences(manifest,at,'http://mining.example/check/').map(item=>item.current),[false,false]);
 assert.deepEqual(SceneSite.licences(manifest,at,'http://mining.example/nudengiin-kharx/').map(item=>item.current),[false,false]);
 // A licence elsewhere, or without a path or a name of its own, is left out or named by its path.
 const odd=structuredClone(manifest);odd.licences.push({{licence:'away',path:'https://other.example/away/',names:{{en:'Away'}}}},{{licence:'nameless',path:'/nameless/'}},{{path:'/x/'}},null);
 assert.deepEqual(SceneSite.licences(odd,at,'http://mining.example/nameless/').map(item=>[item.licence,item.names,item.current]),
  [['nergui-undur',{{en:'Nergui Undur',mn:'{NU_MN}'}},false],['nudengiin-khar',{{en:'Nudengiin Khar',mn:'{NKH_MN}'}},false],['nameless',{{}},true]]);
 // No manifest, or one of another kind, lists no licence.
 for(const fetcher of [served(manifest,false),served(new Error('offline')),served('<html>not json</html>'),served({{...manifest,format:'other/1'}}),served({{format:manifest.format}}),served(null)])
  assert.deepEqual(await SceneSite.load('http://mining.example/nudengiin-khar/',fetcher),[]);
 finished=true;
}})().catch(error=>{{console.error(error);process.exitCode=1;}});
"""
    viewer = SRC_PRODUCTS / "viewer"
    run_node(
        node,
        tmp_path,
        (viewer / "scene_i18n.js").read_text(encoding="utf-8")
        + (viewer / "scene_site.js").read_text(encoding="utf-8")
        + checks,
    )


# The tests open no socket, so a page "served" from ``__ADDRESS__`` is the page from disk with
# fetch answering for that server: the manifest, or a missing file for null. The page's own
# start-up, which found no server, is then run again for that address.
SWITCHER_CHECKS = r"""
(() => {
 const result={asked:[]},address=__ADDRESS__,manifest=__MANIFEST__;
 const finish=()=>{const out=document.createElement('pre');out.id='site-result';out.textContent=JSON.stringify(result);document.body.append(out);};
 let ready=SceneSite.ready;
 if(address){
  window.fetch=(url,init)=>{result.asked.push([String(url),init&&init.cache]);
   return Promise.resolve(manifest===null?{ok:false,json:()=>Promise.reject(Error('not found'))}:{ok:true,json:()=>Promise.resolve(manifest)});};
  ready=SceneSite.install(address);}
 ready.then(found=>{
  try{
   const button=document.getElementById('licence-switch'),menu=document.getElementById('licence-menu'),title=document.getElementById('toolbar-title');
   const items=()=>[...menu.querySelectorAll('a')].map(a=>({text:a.textContent,href:a.getAttribute('href'),current:a.getAttribute('aria-current'),lang:a.lang,role:a.getAttribute('role')}));
   result.found=found.length;
   result.button={hidden:button.hidden,shown:button.checkVisibility(),title:button.title,label:button.getAttribute('aria-label'),expanded:button.getAttribute('aria-expanded')};
   result.menuShown=menu.checkVisibility();
   if(!found.length){finish();return;}
   result.title=title.textContent;
   button.click();
   const box=menu.getBoundingClientRect(),toolbar=document.getElementById('toolbar').getBoundingClientRect();
   result.opened={shown:menu.checkVisibility(),expanded:button.getAttribute('aria-expanded'),items:items(),
    underTitle:Math.abs(box.left-title.getBoundingClientRect().left)<1&&Math.abs(box.top-toolbar.bottom)<1};
   // Esc closes the menu and leaves the page's own Esc alone.
   menu.querySelector('a').focus();
   menu.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape',bubbles:true}));
   result.escaped={shown:menu.checkVisibility(),focus:document.activeElement===button};
   // The licence's name opens it too, the arrow key moves through it, a click elsewhere closes it.
   title.click();result.titleOpens=menu.checkVisibility();
   const links=[...menu.querySelectorAll('a')];links[0].focus();
   menu.dispatchEvent(new KeyboardEvent('keydown',{key:'ArrowDown',bubbles:true}));result.arrowMoves=document.activeElement===links[1];
   document.getElementById('coords').click();result.outsideCloses=!menu.checkVisibility();
   // Choosing the page's own licence only closes the menu.
   button.click();const before=location.href;
   menu.querySelector('[aria-current=page]').click();
   result.ownCloses={shown:menu.checkVisibility(),stayed:location.href===before};
   document.querySelector('[data-language="mn"]').click();
   result.mongolian={items:items().map(item=>[item.text,item.lang]),title:button.title,label:button.getAttribute('aria-label'),licence:title.textContent};
  }catch(error){result.error=String(error&&error.stack||error);}
  finish();
 });
})();
"""


def _switcher(tmp_path: Path, address: str | None, manifest: dict | None) -> dict:
    browser = require_browser("the licence switcher of a served view")
    scene = _scene()
    scene.update(
        project="Nudengiin Khar",
        run_id="nkh-scene-r1",
        translations={"mn": {"Nudengiin Khar": NKH_MN}},
    )
    checks = SWITCHER_CHECKS.replace("__ADDRESS__", json.dumps(address)).replace(
        "__MANIFEST__", json.dumps(manifest, ensure_ascii=False)
    )
    page = before_first_draw(render_scene_html(scene), checks)
    tmp_path.mkdir(parents=True, exist_ok=True)
    return browser_result(browser, tmp_path, page, "site-result", budget_ms=5000, timeout=90)


def test_a_served_view_offers_its_sites_licences_from_its_name(tmp_path):
    result = _switcher(tmp_path, "http://mining.example/nudengiin-khar/", _manifest())
    assert "error" not in result, result["error"]
    assert result["asked"] == [["http://mining.example/site.json", "no-cache"]]
    assert result["found"] == 2
    assert result["button"] == {
        "hidden": False,
        "shown": True,
        "title": "Change licence",
        "label": "Change licence",
        "expanded": "false",
    }
    assert result["menuShown"] is False and result["title"] == "Nudengiin Khar"
    assert result["opened"]["shown"] and result["opened"]["expanded"] == "true"
    assert result["opened"]["underTitle"]
    assert result["opened"]["items"] == [
        {
            "text": "Nergui Undur",
            "href": "http://mining.example/nergui-undur/",
            "current": None,
            "lang": "en",
            "role": "menuitem",
        },
        {
            "text": "Nudengiin Khar",
            "href": "http://mining.example/nudengiin-khar/",
            "current": "page",
            "lang": "en",
            "role": "menuitem",
        },
    ]
    assert result["escaped"] == {"shown": False, "focus": True}
    assert result["titleOpens"] and result["arrowMoves"] and result["outsideCloses"]
    assert result["ownCloses"] == {"shown": False, "stayed": True}
    assert result["mongolian"] == {
        "items": [[NU_MN, "mn"], [NKH_MN, "mn"]],
        "title": "Тусгай зөвшөөрөл солих",
        "label": "Тусгай зөвшөөрөл солих",
        "licence": NKH_MN,
    }


def test_a_view_from_disk_or_a_site_without_a_manifest_shows_no_arrow(tmp_path):
    hidden = {
        "found": 0,
        "button": {
            "hidden": True,
            "shown": False,
            "title": "Change licence",
            "label": None,
            "expanded": "false",
        },
        "menuShown": False,
    }
    # From disk the page asks no server for anything.
    assert _switcher(tmp_path / "disk", None, _manifest()) == {"asked": [], **hidden}
    served = _switcher(tmp_path / "bare", "http://mining.example/nudengiin-khar/", None)
    assert served == {"asked": [["http://mining.example/site.json", "no-cache"]], **hidden}
