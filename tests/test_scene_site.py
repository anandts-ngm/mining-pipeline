"""The licence switcher and the Documents button of a 3-D view a web site serves: an arrow at the
licence's name opens the site's licences, and the Documents button the licence's QGIS project and
PDFs, read from the manifest the site commands write; a view opened from disk, or from a server
without a manifest, shows neither."""

from __future__ import annotations

import json
from pathlib import Path

from mining_pipeline.engine.publication.site_documents import MONGOLIAN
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
MAGNETICS_PDF = "nkh-mag-r1/Nudengiin_Khar_Magnetics_Package.pdf"
PACKAGE_PDF = "nkh-ip-r1/Nudengiin_Khar_IP_Package.pdf"
AREA_PDF = "nkh-ip-r1/Nudengiin_Khar_IP_Altan_Jim.pdf"
#: Nudengiin Khar's documents, each with its kind, group, file, title and size, in the order
#: ``site documents`` lists them: by group.
FILES = [
    (
        "qgis-project",
        "QGIS project",
        PROJECT_ZIP,
        "Nudengiin Khar Licence QGIS project",
        96_412_345,
    ),
    ("pdf", "Magnetics", MAGNETICS_PDF, "Nudengiin Khar Magnetics Package", 31_200_000),
    ("pdf", "IP", PACKAGE_PDF, "Nudengiin Khar IP Package", 26_012_000),
    ("pdf", "IP", AREA_PDF, "Nudengiin Khar IP Altan Jim", 512_300),
]


def _documents(files=FILES, *, grouped: bool = True) -> dict[str, LicenceState]:
    """Nudengiin Khar's documents release as ``site documents`` records it; without ``grouped``,
    as it recorded them before documents had groups."""

    record = {
        "published_at": "2026-11-11T03:00:00+00:00",
        "documents": [
            {
                "file": file,
                "kind": kind,
                **({"group": group} if grouped else {}),
                "title": title,
                "what": "A package",
                "run_id": file.split("/")[0],
                "bytes": size,
                "sha256": "0" * 64,
            }
            for kind, group, file, title, size in files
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
const withoutGroups={json.dumps(_manifest(_documents(grouped=False)), ensure_ascii=False)};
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
  {{kind:'qgis-project',group:'QGIS project',title:'Nudengiin Khar Licence QGIS project',runId:'nkh-licence-r1',href:'http://mining.example/documents/nudengiin-khar/{PROJECT_ZIP}',bytes:96412345}},
  {{kind:'pdf',group:'Magnetics',title:'Nudengiin Khar Magnetics Package',runId:'nkh-mag-r1',href:'http://mining.example/documents/nudengiin-khar/{MAGNETICS_PDF}',bytes:31200000}},
  {{kind:'pdf',group:'IP',title:'Nudengiin Khar IP Package',runId:'nkh-ip-r1',href:'http://mining.example/documents/nudengiin-khar/{PACKAGE_PDF}',bytes:26012000}},
  {{kind:'pdf',group:'IP',title:'Nudengiin Khar IP Altan Jim',runId:'nkh-ip-r1',href:'http://mining.example/documents/nudengiin-khar/{AREA_PDF}',bytes:512300}}]);
 assert.deepEqual(SceneSite.licences(papers,at,'http://mining.example/nergui-undur/')[0].documents,[]);
 // The documents by group, in the order the manifest lists the groups.
 const titles=grouped=>grouped.map(([group,items])=>[group,items.map(item=>item.title)]);
 assert.deepEqual(titles(SceneSite.groups(own.documents)),[['QGIS project',['Nudengiin Khar Licence QGIS project']],
  ['Magnetics',['Nudengiin Khar Magnetics Package']],['IP',['Nudengiin Khar IP Package','Nudengiin Khar IP Altan Jim']]]);
 // One without a group, in a manifest whose others have one, goes under Other, last.
 const strays=[{{...own.documents[2],group:null}},own.documents[0],{{...own.documents[1],group:''}}];
 assert.deepEqual(titles(SceneSite.groups(strays)),[['QGIS project',['Nudengiin Khar Licence QGIS project']],
  ['Other',['Nudengiin Khar IP Package','Nudengiin Khar Magnetics Package']]]);
 // A manifest written before documents had groups gives none, so its documents are one list.
 const old=SceneSite.licences(withoutGroups,at,'http://mining.example/nudengiin-khar/')[1];
 assert.deepEqual(old.documents.map(item=>[item.group,item.title]),own.documents.map(item=>[null,item.title]));
 assert.equal(SceneSite.groups(old.documents),null);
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
   result.button={hidden:button.hidden,shown:button.checkVisibility(),tip:SceneToolbar.tip(button),label:button.getAttribute('aria-label'),expanded:button.getAttribute('aria-expanded')};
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
   result.mongolian={items:items().map(item=>[item.text,item.lang]),tip:SceneToolbar.tip(button),label:button.getAttribute('aria-label'),licence:title.textContent};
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
        "tip": "Change licence",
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
        "tip": "Тусгай зөвшөөрөл солих",
        "label": "Тусгай зөвшөөрөл солих",
        "licence": NKH_MN,
    }


def test_a_view_from_disk_or_a_site_without_a_manifest_shows_no_arrow(tmp_path):
    hidden = {
        "found": 0,
        "button": {
            "hidden": True,
            "shown": False,
            "tip": "Change licence",
            # The toolbar names its icon buttons whether or not they are shown.
            "label": "Change licence",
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
   const key=(target,name)=>target.dispatchEvent(new KeyboardEvent('keydown',{key:name,bubbles:true}));
   // The documents the panel shows: the selected tab's, or every one where there are no tabs.
   const items=()=>[...panel.querySelectorAll('a.document')].filter(a=>a.checkVisibility()).map(a=>({text:a.querySelector('span').textContent,size:a.querySelector('small').textContent,href:a.getAttribute('href'),download:a.hasAttribute('download'),target:a.getAttribute('target'),rel:a.getAttribute('rel')}));
   const titles=()=>items().map(item=>item.text);
   const tabs=()=>[...panel.querySelectorAll('[role=tab]')];
   const chosen=()=>tabs().filter(tab=>tab.getAttribute('aria-selected')==='true').map(tab=>tab.textContent);
   const focused=()=>{const at=document.activeElement;
    return at===button?'button':at.getAttribute('role')==='tab'?'tab '+at.textContent:at.matches('a.document')?at.querySelector('span').textContent:at.className;};
   result.button={hidden:button.hidden,shown:button.checkVisibility(),text:button.textContent,tip:SceneToolbar.tip(button),expanded:button.getAttribute('aria-expanded')};
   result.panelShown=panel.checkVisibility();
   if(button.hidden){finish();return;}
   button.click();
   const box=panel.getBoundingClientRect(),heading=panel.querySelector('h2'),bar=panel.querySelector('[role=tablist]');
   result.opened={shown:panel.checkVisibility(),expanded:button.getAttribute('aria-expanded'),heading:heading.textContent,
    labelled:panel.getAttribute('aria-labelledby')===heading.id,tablist:bar&&bar.getAttribute('aria-labelledby')===heading.id,
    tabs:tabs().map(tab=>{const sheet=document.getElementById(tab.getAttribute('aria-controls'));
     return {text:tab.textContent,selected:tab.getAttribute('aria-selected'),tabindex:tab.tabIndex,role:sheet&&sheet.getAttribute('role'),
      labelled:!!sheet&&sheet.getAttribute('aria-labelledby')===tab.id,shown:!!sheet&&sheet.checkVisibility()};}),
    items:items(),all:[panel.querySelector('a.all').textContent,panel.querySelector('a.all').getAttribute('href')],
    inside:box.left>=0&&box.right<=window.innerWidth+0.5&&box.bottom<=window.innerHeight&&Math.abs(box.top-document.getElementById('toolbar').getBoundingClientRect().bottom)<1};
   // A long group scrolls inside its tab, under the tabs, and the panel itself does not.
   const list=panel.querySelector('[role=tabpanel]:not([hidden])')||panel.querySelector('ul');
   result.scrolls={panel:panel.scrollHeight>panel.clientHeight+1,list:list.scrollHeight>list.clientHeight+1};
   if(bar){
    // A click on a tab shows its group alone, and the panel stays open.
    tabs().at(-1).click();
    result.clicked={chosen:chosen(),items:items(),shown:panel.checkVisibility()};
    // The left and right arrows move between the tabs, round from the last to the first.
    tabs().at(-1).focus();key(document.activeElement,'ArrowRight');
    result.right={chosen:chosen(),focus:focused(),items:titles()};
    key(document.activeElement,'ArrowLeft');result.left={chosen:chosen(),focus:focused()};
    // The up and down arrows move through the group's links and the documents page's.
    result.down=[];for(let i=0;i<4;i++){key(document.activeElement,'ArrowDown');result.down.push(focused());}
    key(document.activeElement,'ArrowUp');result.up=focused();
   }else{
    const links=[...panel.querySelectorAll('a')];links[0].focus();
    key(panel,'ArrowDown');result.arrowMoves=document.activeElement===links[1];
   }
   // Esc closes the panel and gives the focus back to the button.
   key(document.activeElement,'Escape');
   result.escaped={shown:panel.checkVisibility(),focus:document.activeElement===button};
   // Opened again, from the keyboard, it shows the group last chosen with its tab focused.
   key(button,'ArrowDown');result.reopened={shown:panel.checkVisibility(),chosen:chosen(),focus:focused()};
   document.getElementById('coords').click();result.outsideCloses=!panel.checkVisibility();
   document.querySelector('[data-language="mn"]').click();button.click();
   result.mongolian={text:button.textContent,tip:SceneToolbar.tip(button),heading:panel.querySelector('h2').textContent,tabs:tabs().map(tab=>tab.textContent),
    chosen:chosen(),items:titles(),all:panel.querySelector('a.all').textContent};
   if(bar){tabs()[0].click();result.mongolian.first=titles();}
  }catch(error){result.error=String(error&&error.stack||error);}
  finish();
 });
})();
"""


def _documents_panel(
    tmp_path: Path, address: str | None, manifest: dict | None, window: str = "1200,800"
) -> dict:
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
        browser, tmp_path, page, "documents-result", window=window, budget_ms=5000, timeout=90
    )


BUTTON = {
    "hidden": False,
    "shown": True,
    "text": "Documents",
    "tip": "The licence's QGIS project to download and its reports to read",
    "expanded": "false",
}
BASE = "http://mining.example/documents/nudengiin-khar/"
#: The project as the panel lists it: in the page's words, a download.
PROJECT_ITEM = {
    "text": "QGIS project",
    "size": "96.4 MB",
    "href": BASE + PROJECT_ZIP,
    "download": True,
    "target": None,
    "rel": None,
}


def _pdf_item(file: str, title: str, size: str) -> dict:
    """A PDF as the panel lists it: by its recorded title, opened in a new tab to be read."""

    return {
        "text": title,
        "size": size,
        "href": BASE + file,
        "download": False,
        "target": "_blank",
        "rel": "noopener",
    }


def test_a_served_view_offers_its_documents_in_a_tab_for_each_group(tmp_path):
    result = _documents_panel(
        tmp_path, "http://mining.example/nudengiin-khar/", _manifest(_documents())
    )
    assert "error" not in result, result["error"]
    assert result["button"] == BUTTON
    assert result["panelShown"] is False
    ip = [
        _pdf_item(PACKAGE_PDF, "Nudengiin Khar IP Package", "26.0 MB"),
        _pdf_item(AREA_PDF, "Nudengiin Khar IP Altan Jim", "512 kB"),
    ]
    # A tab for each group with its count, in the manifest's order, the first selected and in the
    # Tab order alone, each controlling the panel of its group, of which only the first shows.
    tabs = [("QGIS project 1", "true", 0), ("Magnetics 1", "false", -1), ("IP 2", "false", -1)]
    assert result["opened"] == {
        "shown": True,
        "expanded": "true",
        "heading": "Documents",
        "labelled": True,
        "tablist": True,
        "tabs": [
            {
                "text": text,
                "selected": selected,
                "tabindex": tabindex,
                "role": "tabpanel",
                "labelled": True,
                "shown": selected == "true",
            }
            for text, selected, tabindex in tabs
        ],
        "items": [PROJECT_ITEM],
        "all": ["All documents, with their checksums", BASE],
        "inside": True,
    }
    assert result["scrolls"] == {"panel": False, "list": False}
    # The IP tab shows the IP PDFs alone, each opened in a new tab to be read.
    assert result["clicked"] == {"chosen": ["IP 2"], "items": ip, "shown": True}
    assert result["right"] == {
        "chosen": ["QGIS project 1"],
        "focus": "tab QGIS project 1",
        "items": ["QGIS project"],
    }
    assert result["left"] == {"chosen": ["IP 2"], "focus": "tab IP 2"}
    titles = ["Nudengiin Khar IP Package", "Nudengiin Khar IP Altan Jim"]
    assert result["down"] == [*titles, "all", titles[0]]
    assert result["up"] == "all"
    assert result["escaped"] == {"shown": False, "focus": True}
    assert result["reopened"] == {"shown": True, "chosen": ["IP 2"], "focus": "tab IP 2"}
    assert result["outsideCloses"]
    assert result["mongolian"] == {
        "text": "Баримт бичиг",
        "tip": "Тусгай зөвшөөрлийн QGIS төслийг татаж авах, тайлангуудыг нээж унших",
        "heading": "Баримт бичиг",
        "tabs": ["QGIS төсөл 1", "Соронзон хайгуул 1", "Өдөөгдсөн туйлшрал (ӨТ) 2"],
        "chosen": ["Өдөөгдсөн туйлшрал (ӨТ) 2"],
        "items": titles,
        "all": "Бүх баримт бичиг, хяналтын нийлбэрийн хамт",
        "first": ["QGIS төсөл"],
    }


def test_a_long_group_scrolls_within_its_tab(tmp_path):
    lines = [
        (
            "pdf",
            "IP",
            f"nkh-ip-r1/Nudengiin_Khar_IP_L{n:02d}.pdf",
            f"Nudengiin Khar IP L{n:02d}",
            900,
        )
        for n in range(60)
    ]
    manifest = _manifest(_documents([*lines, FILES[1]]))
    result = _documents_panel(
        tmp_path, "http://mining.example/nudengiin-khar/", manifest, window="1200,500"
    )
    assert "error" not in result, result["error"]
    assert [tab["text"] for tab in result["opened"]["tabs"]] == ["IP 60", "Magnetics 1"]
    assert len(result["opened"]["items"]) == 60 and result["opened"]["inside"]
    assert result["scrolls"] == {"panel": False, "list": True}


def test_a_manifest_written_before_groups_lists_every_document_at_once(tmp_path):
    manifest = _manifest(_documents(grouped=False))
    assert {file["group"] for file in manifest["licences"][1]["documents"]["files"]} == {None}
    result = _documents_panel(tmp_path, "http://mining.example/nudengiin-khar/", manifest)
    assert "error" not in result, result["error"]
    assert result["button"] == BUTTON
    titles = [
        "QGIS project",
        "Nudengiin Khar Magnetics Package",
        "Nudengiin Khar IP Package",
        "Nudengiin Khar IP Altan Jim",
    ]
    opened = result["opened"]
    assert (opened["tablist"], opened["tabs"]) == (None, [])
    assert opened["items"] == [
        PROJECT_ITEM,
        _pdf_item(MAGNETICS_PDF, titles[1], "31.2 MB"),
        _pdf_item(PACKAGE_PDF, titles[2], "26.0 MB"),
        _pdf_item(AREA_PDF, titles[3], "512 kB"),
    ]
    assert opened["shown"] and opened["inside"] and opened["labelled"]
    assert result["arrowMoves"] and result["outsideCloses"]
    assert result["escaped"] == {"shown": False, "focus": True}
    assert result["reopened"] == {"shown": True, "chosen": [], "focus": "QGIS project"}
    assert result["mongolian"]["tabs"] == []
    assert result["mongolian"]["items"] == ["QGIS төсөл", *titles[1:]]


def test_the_view_names_each_group_as_the_documents_page_does(tmp_path):
    node = require_node("the documents' groups in the view's dictionary")
    checks = f"""
const assert=require('node:assert/strict');
const groups={json.dumps(MONGOLIAN, ensure_ascii=False)};
SceneI18n.set('mn');
assert.deepEqual(Object.fromEntries(Object.keys(groups).map(name=>[name,SceneI18n.t(name)])),groups);
"""
    script = (SRC_PRODUCTS / "viewer" / "scene_i18n.js").read_text(encoding="utf-8") + checks
    run_node(node, tmp_path, script)


def test_no_documents_button_from_disk_or_for_a_licence_without_documents(tmp_path):
    hidden = {
        "button": {
            "hidden": True,
            "shown": False,
            "text": "Documents",
            "tip": "The licence's QGIS project to download and its reports to read",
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
