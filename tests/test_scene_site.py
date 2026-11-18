"""The licence switcher and the Documents button of a 3-D view a web site serves: an arrow at the
licence's name opens the site's licences, and the Documents button the licence's QGIS project and
PDFs, read from the manifest the site commands write; a view opened from disk, or from a server
without a manifest, shows neither."""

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


PROJECT_ZIP = "nkh-licence-r1/Nudengiin_Khar_Licence_QGIS_Project.zip"
PACKAGE_PDF = "nkh-ip-r1/Nudengiin_Khar_IP_Package.pdf"
AREA_PDF = "nkh-ip-r1/Nudengiin_Khar_IP_Altan_Jim.pdf"


def _documents() -> dict[str, LicenceState]:
    """Nudengiin Khar's documents release as ``site documents`` records it."""

    files = [
        ("qgis-project", PROJECT_ZIP, "Nudengiin Khar Licence QGIS project", 96_412_345),
        ("pdf", PACKAGE_PDF, "Nudengiin Khar IP Package", 26_012_000),
        ("pdf", AREA_PDF, "Nudengiin Khar IP Altan Jim", 512_300),
    ]
    record = {
        "published_at": "2026-11-11T03:00:00+00:00",
        "documents": [
            {
                "file": file,
                "kind": kind,
                "title": title,
                "what": "IP package",
                "run_id": file.split("/")[0],
                "bytes": size,
                "sha256": "0" * 64,
            }
            for kind, file, title, size in files
        ],
    }
    return {"nudengiin-khar": LicenceState("20261111T030000Z_documents", record=record)}


def _manifest(documents: dict[str, LicenceState] | None = None) -> dict:
    """Two licences as the site command lists them, with ``documents`` shown."""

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
    return site_front(site, shown, documents).manifest


def test_a_page_reads_its_sites_licences_and_knows_its_own(tmp_path):
    node = require_node("the licence switcher's manifest reading")
    checks = f"""
const assert=require('node:assert/strict');
const manifest={json.dumps(_manifest(), ensure_ascii=False)};
const withDocuments={json.dumps(_manifest(_documents()), ensure_ascii=False)};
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
  {{licence:'nergui-undur',href:'http://mining.example/nergui-undur/',names:{{en:'Nergui Undur',mn:'{NU_MN}'}},current:false,documents:[],documentsHref:null}},
  {{licence:'nudengiin-khar',href:'http://mining.example/nudengiin-khar/',names:{{en:'Nudengiin Khar',mn:'{NKH_MN}'}},current:true,documents:[],documentsHref:null}}]);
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
 // A licence's documents, each at its address on the page's server; one elsewhere, or without
 // an address or a title, is left out.
 const papers=structuredClone(withDocuments);const listed=papers.licences[1].documents;
 listed.files.push({{title:'Away',url:'https://other.example/a.pdf',bytes:1}},{{title:'No address'}},{{url:'/documents/x.pdf'}},null);
 const own=SceneSite.licences(papers,at,'http://mining.example/nudengiin-khar/')[1];
 assert.equal(own.documentsHref,'http://mining.example/documents/nudengiin-khar/');
 assert.deepEqual(own.documents,[
  {{kind:'qgis-project',title:'Nudengiin Khar Licence QGIS project',runId:'nkh-licence-r1',href:'http://mining.example/documents/nudengiin-khar/{PROJECT_ZIP}',bytes:96412345}},
  {{kind:'pdf',title:'Nudengiin Khar IP Package',runId:'nkh-ip-r1',href:'http://mining.example/documents/nudengiin-khar/{PACKAGE_PDF}',bytes:26012000}},
  {{kind:'pdf',title:'Nudengiin Khar IP Altan Jim',runId:'nkh-ip-r1',href:'http://mining.example/documents/nudengiin-khar/{AREA_PDF}',bytes:512300}}]);
 assert.deepEqual(SceneSite.licences(papers,at,'http://mining.example/nergui-undur/')[0].documents,[]);
 assert.deepEqual([96412345,2430075,512300,80].map(SceneSite.sizeText),['96.4 MB','2.4 MB','512 kB','1 kB']);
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


DOCUMENTS_CHECKS = r"""
(() => {
 const result={},address=__ADDRESS__,manifest=__MANIFEST__;
 const finish=()=>{const out=document.createElement('pre');out.id='documents-result';out.textContent=JSON.stringify(result);document.body.append(out);};
 let ready=SceneSite.ready;
 if(address){
  window.fetch=()=>Promise.resolve(manifest===null?{ok:false,json:()=>Promise.reject(Error('not found'))}:{ok:true,json:()=>Promise.resolve(manifest)});
  ready=SceneSite.install(address);}
 ready.then(()=>{
  try{
   const button=document.getElementById('documents-open'),panel=document.getElementById('documents-panel');
   const items=()=>[...panel.querySelectorAll('a.document')].map(a=>({text:a.querySelector('span').textContent,size:a.querySelector('small').textContent,href:a.getAttribute('href'),download:a.hasAttribute('download'),target:a.getAttribute('target'),rel:a.getAttribute('rel')}));
   result.button={hidden:button.hidden,shown:button.checkVisibility(),text:button.textContent,title:button.title,expanded:button.getAttribute('aria-expanded')};
   result.panelShown=panel.checkVisibility();
   if(button.hidden){finish();return;}
   button.click();
   const box=panel.getBoundingClientRect();
   result.opened={shown:panel.checkVisibility(),expanded:button.getAttribute('aria-expanded'),heading:panel.querySelector('h2').textContent,
    labelled:panel.getAttribute('aria-labelledby')===panel.querySelector('h2').id,items:items(),
    all:[panel.querySelector('a.all').textContent,panel.querySelector('a.all').getAttribute('href')],
    inside:box.left>=0&&box.right<=window.innerWidth+0.5&&Math.abs(box.top-document.getElementById('toolbar').getBoundingClientRect().bottom)<1};
   // The arrow key moves through the list; Esc closes it and gives the focus back to the button.
   const links=[...panel.querySelectorAll('a')];links[0].focus();
   panel.dispatchEvent(new KeyboardEvent('keydown',{key:'ArrowDown',bubbles:true}));result.arrowMoves=document.activeElement===links[1];
   panel.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape',bubbles:true}));
   result.escaped={shown:panel.checkVisibility(),focus:document.activeElement===button};
   button.click();document.getElementById('coords').click();result.outsideCloses=!panel.checkVisibility();
   document.querySelector('[data-language="mn"]').click();button.click();
   result.mongolian={text:button.textContent,title:button.title,heading:panel.querySelector('h2').textContent,items:items().map(item=>item.text),all:panel.querySelector('a.all').textContent};
  }catch(error){result.error=String(error&&error.stack||error);}
  finish();
 });
})();
"""


def _documents_panel(tmp_path: Path, address: str | None, manifest: dict | None) -> dict:
    browser = require_browser("the Documents button of a served view")
    scene = _scene()
    scene.update(
        project="Nudengiin Khar",
        run_id="nkh-scene-r1",
        translations={"mn": {"Nudengiin Khar": NKH_MN}},
    )
    checks = DOCUMENTS_CHECKS.replace("__ADDRESS__", json.dumps(address)).replace(
        "__MANIFEST__", json.dumps(manifest, ensure_ascii=False)
    )
    page = before_first_draw(render_scene_html(scene), checks)
    tmp_path.mkdir(parents=True, exist_ok=True)
    return browser_result(
        browser, tmp_path, page, "documents-result", window="1200,800", budget_ms=5000, timeout=90
    )


def test_a_served_view_offers_its_project_to_download_and_its_reports_to_read(tmp_path):
    result = _documents_panel(
        tmp_path, "http://mining.example/nudengiin-khar/", _manifest(_documents())
    )
    assert "error" not in result, result["error"]
    assert result["button"] == {
        "hidden": False,
        "shown": True,
        "text": "Documents",
        "title": "The licence's QGIS project to download and its reports to read",
        "expanded": "false",
    }
    assert result["panelShown"] is False
    base = "http://mining.example/documents/nudengiin-khar/"
    assert result["opened"] == {
        "shown": True,
        "expanded": "true",
        "heading": "Documents",
        "labelled": True,
        # The licence project first, in the page's words; each PDF by its recorded title.
        "items": [
            {
                "text": "QGIS project",
                "size": "96.4 MB",
                "href": base + PROJECT_ZIP,
                "download": True,
                "target": None,
                "rel": None,
            },
            # A PDF opens in a new tab to be read, never as a download.
            {
                "text": "Nudengiin Khar IP Package",
                "size": "26.0 MB",
                "href": base + PACKAGE_PDF,
                "download": False,
                "target": "_blank",
                "rel": "noopener",
            },
            {
                "text": "Nudengiin Khar IP Altan Jim",
                "size": "512 kB",
                "href": base + AREA_PDF,
                "download": False,
                "target": "_blank",
                "rel": "noopener",
            },
        ],
        "all": ["All documents, with their checksums", base],
        "inside": True,
    }
    assert result["arrowMoves"] and result["outsideCloses"]
    assert result["escaped"] == {"shown": False, "focus": True}
    assert result["mongolian"] == {
        "text": "Баримт бичиг",
        "title": "Тусгай зөвшөөрлийн QGIS төслийг татаж авах, тайлангуудыг нээж унших",
        "heading": "Баримт бичиг",
        "items": ["QGIS төсөл", "Nudengiin Khar IP Package", "Nudengiin Khar IP Altan Jim"],
        "all": "Бүх баримт бичиг, хяналтын нийлбэрийн хамт",
    }


def test_no_documents_button_from_disk_or_for_a_licence_without_documents(tmp_path):
    hidden = {
        "button": {
            "hidden": True,
            "shown": False,
            "text": "Documents",
            "title": "The licence's QGIS project to download and its reports to read",
            "expanded": "false",
        },
        "panelShown": False,
    }
    assert _documents_panel(tmp_path / "disk", None, _manifest(_documents())) == hidden
    # The site lists documents of Nudengiin Khar only, so Nergui Undur's view offers none.
    nergui = "http://mining.example/nergui-undur/"
    assert _documents_panel(tmp_path / "other", nergui, _manifest(_documents())) == hidden
    nudengiin = "http://mining.example/nudengiin-khar/"
    assert _documents_panel(tmp_path / "bare", nudengiin, _manifest()) == hidden
