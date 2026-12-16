"""The load bar of a 3-D view: a page gives its own size and cuts its data into parts, each
followed by a script giving the share of the page read before it, so the bar, first in the page,
counts the page as it is read, says the view is being prepared once all of it is, and goes when
the view is drawn; a page that cannot start says why. The licence switcher measures the next
licence's page as it arrives and then opens it, the browser taking it from its cache; Esc or
Cancel stops it and leaves the page as it was."""

from __future__ import annotations

import contextlib
import html
import json
import os
import re
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from mining_pipeline.core.datasets.scene_transport import read_scene_payload
from mining_pipeline.engine.publication.headless import command
from mining_pipeline.engine.publication.web_site import LicenceState, WebSite, site_front
from mining_pipeline.products import glossary, scene_browser
from mining_pipeline.products.scene_assets import write_scene_document
from mining_pipeline.products.scene_browser import render_scene_html
from tests.helpers.browser import (
    before_first_draw,
    browser_result,
    require_browser,
    require_node,
    run_node,
    viewer_scripts,
)
from tests.helpers.scenes import _scene

NU_MN = "Нэргүй өндөр"
NKH_MN = "Нүдэнгийн хар"
#: A part of the data small enough that a test scene is cut into several.
PART = 2_000


def _licence(project: str, mongolian: str, padding: int = 12_000) -> dict:
    """A licence's view whose scene is long enough to be cut into several parts."""

    scene = _scene()
    scene.update(project=project, translations={"mn": {project: mongolian}})
    # Notes nobody reads, standing for the megabytes of a licence's meshes and images.
    scene["test_padding"] = [f"{k:08d}" * 8 for k in range(padding // 64)]
    return scene


def _data_elements(page: str) -> list[tuple[str, str, int, int]]:
    """Each JSON element of the page: whether it has an id or continues one, that id, and where
    its text starts and ends."""

    opening = r'<script (id|data-continues)="([^"]+)" type="application/json">'
    return [
        (match[1], match[2], match.end(), page.index("</script>", match.end()))
        for match in re.finditer(opening, page)
    ]


def test_a_page_gives_its_size_and_tells_the_load_bar_how_far_each_part_of_its_data_reaches(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(scene_browser, "DATA_PART_CHARS", PART)
    scene = _licence("Nergui Undur", NU_MN)
    path = write_scene_document(tmp_path / "View.html", scene)
    page = path.read_text(encoding="utf8")
    data = path.read_bytes()
    assert page.encode("utf8") == data
    # The head gives the page's size in bytes first.
    head = re.match(
        r'<!DOCTYPE html>\n<html lang="en"><head><meta charset="utf-8">'
        r'<meta name="mining-pipeline:page-bytes" content="(\d+)">',
        page,
    )
    assert head and int(head[1]) == len(data)
    # The scene's JSON in parts of at most PART characters, the first the element of id scene,
    # each later one continuing it, then the drill logs' the same way, then the records every page
    # carries whole, whatever its licence: the two styles and the glossary.
    elements = _data_elements(page)
    kinds = [(kind, name) for kind, name, _, _ in elements]
    scenes = kinds.index(("id", "drill-log-data"))
    assert scenes >= 3
    whole = [("id", "drillhole-style"), ("id", "scene-style"), ("id", "glossary-data")]
    assert kinds == [
        ("id", "scene"),
        *[("data-continues", "scene")] * (scenes - 1),
        ("id", "drill-log-data"),
        *[("data-continues", "drill-log-data")] * (len(kinds) - scenes - 1 - len(whole)),
        *whole,
    ]
    parts = elements[: -len(whole)]
    assert all(end - start <= PART for _, _, start, end in parts)
    # Each part of the scene and the drill logs is followed by the share of the page's bytes
    # before it, to four decimals; the records after them, each smaller than a part of the size
    # the pipeline cuts at (the next test), by the view being prepared, before the viewer's own
    # script.
    # A part shorter than a ten-thousandth of the page (the scene's last, a few characters, say)
    # may give the same four decimals as the one before it, so the bytes read are what must grow.
    shares, reached = [], []
    for _, _, _, end in parts:
        after = page[end + len("</script>\n") :]
        read = re.match(r"<script>SceneLoading\.read\((\d\.\d{4})\)</script>\n", after)
        assert read, after[:80]
        before = len(page[: end + len("</script>\n")].encode("utf8"))
        assert float(read[1]) == pytest.approx(before / len(data), abs=5e-5)
        shares.append(float(read[1]))
        reached.append(before)
    assert shares == sorted(shares) and shares[-1] < 1
    assert reached == sorted(reached) and len(set(reached)) == len(reached)
    whole_end = elements[-1][3] + len("</script>\n")
    assert page[whole_end:].startswith("<script>SceneLoading.prepare()</script>\n<script>\n")
    # The bar and the scripts it needs come before the data, with the licence's names.
    bar, early = page.index('<div id="page-load"'), page.index("const SceneLoading")
    assert bar < early < elements[0][2] and page.index("<canvas") > early
    names = re.search(r'<div id="page-load" data-names="([^"]*)">', page)
    assert names and json.loads(html.unescape(names[1])) == {
        "en": "Nergui Undur",
        "mn": NU_MN,
    }
    # The pipeline reads the scene back whole from its parts.
    assert read_scene_payload(path, hydrate=False)["test_padding"] == scene["test_padding"]
    assert read_scene_payload(path, hydrate=False)["project"] == "Nergui Undur"


def test_a_page_without_a_project_or_much_data_still_has_its_bar_and_one_part_each():
    page = render_scene_html({})
    elements = _data_elements(page)
    assert [(kind, name) for kind, name, _, _ in elements] == [
        ("id", "scene"),
        ("id", "drill-log-data"),
        ("id", "drillhole-style"),
        ("id", "scene-style"),
        ("id", "glossary-data"),
    ]
    # The glossary is written whole, not cut into parts the load bar counts: smaller than one
    # part of the data, the bar waits no longer on it than on any part.
    _, _, start, end = elements[-1]
    assert json.loads(page[start:end]) == glossary.payload()
    assert end - start < scene_browser.DATA_PART_CHARS
    assert '<div id="page-load" data-names="{}">' in page
    size = re.search(r'name="mining-pipeline:page-bytes" content="(\d+)"', page)
    assert size and int(size[1]) == len(page.encode("utf8"))


# Put before the page's bar: the language the reader last chose, as the browser keeps it.
LANGUAGE = "<script>localStorage.setItem('mining-pipeline.scene.language',__LANGUAGE__);</script>"
# Put after the bar's script, before the data: what the bar shows at first, then each time a part
# of the data reports and when the data is all read, and whether it is gone once the page has
# loaded.
BAR_PROBE = r"""<script>
(() => {
 const bar=document.getElementById('page-load-bar'),fill=bar.firstElementChild;
 const state=step=>({step,name:document.getElementById('page-load-name').textContent,
  status:document.getElementById('page-load-status').textContent,indeterminate:bar.classList.contains('indeterminate'),
  now:bar.getAttribute('aria-valuenow'),text:bar.getAttribute('aria-valuetext'),role:bar.getAttribute('role'),
  label:document.getElementById(bar.getAttribute('aria-labelledby')).textContent,shown:document.getElementById('page-load').checkVisibility(),
  slide:getComputedStyle(fill).animationName,sheen:getComputedStyle(fill,'::after').animationName,
  cancel:document.getElementById('page-load-cancel').checkVisibility()});
 window.barSteps=[state('first')];
 const read=SceneLoading.read,prepare=SceneLoading.prepare;
 SceneLoading.read=share=>{read(share);barSteps.push({share,...state('read')});};
 SceneLoading.prepare=()=>{prepare();barSteps.push(state('prepare'));};
 // Once the page has loaded, whether its view was drawn or not.
 window.addEventListener('load',()=>setTimeout(()=>{
  const warning=document.getElementById('warn');
  const result={steps:barSteps,shownAfter:document.getElementById('page-load').checkVisibility(),
   warning:warning.hidden?null:warning.textContent};
  const out=document.createElement('pre');out.id='bar-result';out.textContent=JSON.stringify(result);document.body.append(out);
 },50));
})();
</script>"""


def _bar_page(page: str, language: str = "en") -> str:
    language_script = LANGUAGE.replace("__LANGUAGE__", json.dumps(language))
    page = page.replace('<div id="page-load"', language_script + '<div id="page-load"', 1)
    return page.replace("\n<canvas", BAR_PROBE + "\n<canvas", 1)


def _bar(tmp_path: Path, page: str, *, flags: tuple[str, ...] = ()) -> dict:
    browser = require_browser("the 3-D view's load bar")
    tmp_path.mkdir(parents=True, exist_ok=True)
    return browser_result(
        browser, tmp_path, page, "bar-result", budget_ms=5000, timeout=90, flags=flags,
        language=None,
    )  # fmt: skip


def test_the_load_bar_counts_the_page_as_it_is_read_and_goes_once_the_view_is_drawn(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(scene_browser, "DATA_PART_CHARS", PART)
    page = render_scene_html(_licence("Nergui Undur", NU_MN))
    result = _bar(tmp_path / "en", _bar_page(page))
    steps = result["steps"]
    first, reads, last = steps[0], steps[1:-1], steps[-1]
    # From its first moment it names the licence opening and moves without a share, its
    # moving parts moving.
    assert {key: value for key, value in first.items() if key != "sheen"} == {
        "step": "first", "name": "Opening Nergui Undur…", "status": "", "indeterminate": True,
        "now": None, "text": None, "role": "progressbar", "label": "Opening Nergui Undur…",
        "shown": True, "slide": "page-load-slide", "cancel": False,
    }  # fmt: skip
    # Each part read gives the share of the page read, as a percentage the bar says and a value
    # a screen reader reads, the bar filling with a sheen moving along it.
    shares = [step["share"] for step in reads]
    assert len(reads) >= 4 and shares == sorted(shares) and shares[0] > 0 and shares[-1] < 1
    for step in reads:
        percent = str(int(step["share"] * 100))
        assert (step["status"], step["now"], step["text"]) == (
            f"{percent} %",
            percent,
            f"{percent} %",
        )
        assert not step["indeterminate"] and step["shown"] and step["sheen"] == "page-load-sheen"
    # Once all the data is read the view is prepared, which the page cannot measure.
    assert (last["step"], last["status"], last["text"], last["now"]) == (
        "prepare",
        "Preparing the view…",
        "Preparing the view…",
        None,
    )
    assert last["indeterminate"] and last["slide"] == "page-load-slide"
    # Once the view is drawn the bar has gone, and nothing went wrong.
    assert result["shownAfter"] is False and result["warning"] is None

    mongolian = _bar(tmp_path / "mn", _bar_page(page, "mn"))["steps"]
    assert mongolian[0]["name"] == f"{NU_MN} нээгдэж байна…"
    assert mongolian[-1]["status"] == "Харагдацыг бэлтгэж байна…"


def test_the_load_bar_stands_still_where_the_reader_asks_for_less_motion(tmp_path, monkeypatch):
    monkeypatch.setattr(scene_browser, "DATA_PART_CHARS", PART)
    page = render_scene_html(_licence("Nergui Undur", NU_MN))
    result = _bar(tmp_path, _bar_page(page), flags=("--force-prefers-reduced-motion",))
    steps = result["steps"]
    assert {step["slide"] for step in steps} == {"none"}
    assert {step["sheen"] for step in steps} == {"none"}
    # It still says what it knows.
    assert steps[1]["status"].endswith(" %") and steps[-1]["status"] == "Preparing the view…"


def test_a_page_that_cannot_start_says_why_instead_of_loading_for_ever(tmp_path):
    page = render_scene_html(_licence("Nergui Undur", NU_MN, padding=0))
    broken = page.replace(
        '<script id="scene" type="application/json">{',
        '<script id="scene" type="application/json">{,',
        1,
    )
    result = _bar(tmp_path, _bar_page(broken))
    assert result["shownAfter"] is False
    assert result["warning"].startswith("The view could not be opened: "), result["warning"]


DOWNLOAD_CHECKS = r"""
const assert=require('node:assert/strict'),fs=require('node:fs');
const page=new Uint8Array(fs.readFileSync(__PAGE__)),plain=new Uint8Array(fs.readFileSync(__PLAIN__));
let finished=false;process.on('exit',code=>{if(!code&&!finished){console.error('The checks stopped before their end');process.exitCode=1;}});
// A response whose body is ``chunks``, each handed over when the reader asks for it.
const served=(chunks,headers={},status=200)=>{let pulled=0;
 const fetcher=(url,init)=>{fetcher.asked.push([url,init]);
  const body=new ReadableStream({pull(c){if(pulled<chunks.length)c.enqueue(chunks[pulled++]);else c.close();}},{highWaterMark:0});
  return Promise.resolve(new Response(body,{status,headers}));};
 fetcher.asked=[];fetcher.pulled=()=>pulled;return fetcher;};
const cut=(bytes,size)=>{const out=[];for(let at=0;at<bytes.length;at+=size)out.push(bytes.slice(at,at+size));return out;};
const signal=new AbortController().signal;
const shares=async(fetcher)=>{const seen=[];const size=await SceneSite.download('http://mining.example/nergui-undur/',fetcher,signal,share=>seen.push(share));return {size,seen};};
(async()=>{
 // The page's head gives its size, which counts the bytes fetch hands over, so a compressed
 // response's Content-Length, its size on the wire, is not taken for it.
 const chunks=cut(page,40000),gzip=served(chunks,{'content-encoding':'gzip','content-length':'1234'});
 const measured=await shares(gzip);
 assert.equal(measured.size,page.length);
 assert.equal(gzip.asked[0][0],'http://mining.example/nergui-undur/');
 assert.equal(gzip.asked[0][1].credentials,'same-origin');assert.equal(gzip.asked[0][1].signal,signal);
 // The request leaves the cache to its default, so the copy read is the one the browser keeps.
 assert.equal(gzip.asked[0][1].cache,undefined);
 let read=0;assert.deepEqual(measured.seen,chunks.map(chunk=>(read+=chunk.length)/page.length));
 assert.equal(measured.seen.at(-1),1);
 // Without the mark, an uncompressed body's Content-Length gives the size.
 const length=String(plain.length);
 assert.deepEqual((await shares(served(cut(plain,100000),{'content-length':length}))).seen.at(-1),1);
 // Without either the page is left after its head, unmeasured, for the browser to open.
 const unknown=served(cut(plain,10000),{'content-encoding':'gzip'});
 assert.deepEqual(await shares(unknown),{size:null,seen:[]});
 // It reads 64 K characters at most (the dictionary's Cyrillic takes two bytes a letter), not
 // the page's sixty-odd chunks.
 assert.ok(unknown.pulled()<=10&&plain.length/10000>60,`read ${unknown.pulled()} chunks`);
 // A response that failed, or that the browser may not keep, is not read at all.
 for(const [headers,status] of [[{'cache-control':'no-store'},200],[{'cache-control':'private, No-Store'},200],[{},404]]){
  const left=served(chunks,headers,status);
  assert.deepEqual(await shares(left),{size:null,seen:[]});assert.equal(left.pulled(),0);}
 finished=true;
})().catch(error=>{console.error(error);process.exitCode=1;});
"""


def test_the_switcher_measures_the_next_page_by_the_size_its_head_gives(tmp_path, monkeypatch):
    node = require_node("measuring the next licence's page")
    monkeypatch.setattr(scene_browser, "DATA_PART_CHARS", PART)
    page, plain = tmp_path / "next.html", tmp_path / "unmarked.html"
    text = render_scene_html(_licence("Nergui Undur", NU_MN))
    page.write_bytes(text.encode("utf8"))
    # A page written before pages gave their size.
    plain.write_bytes(
        re.sub(r'<meta name="mining-pipeline:page-bytes"[^>]*>', "", text).encode("utf8")
    )
    run_node(
        node,
        tmp_path,
        viewer_scripts("scene_site.js")
        + DOWNLOAD_CHECKS.replace("__PAGE__", json.dumps(str(page))).replace(
            "__PLAIN__", json.dumps(str(plain))
        ),
    )


def _manifest() -> dict:
    """Nudengiin Khar and Nergui Undur as the site command lists them."""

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


# The page is opened from disk, with fetch answering for the site: its manifest, and the next
# licence's page as a body the checks hand over a chunk at a time. Nothing is ever navigated to.
SWITCH_CHECKS = r"""
(() => {
 const result={},manifest=__MANIFEST__,head=new TextEncoder().encode(__HEAD__);
 const finish=()=>{const out=document.createElement('pre');out.id='switch-result';out.textContent=JSON.stringify(result);document.body.append(out);};
 const tick=()=>new Promise(resolve=>setTimeout(resolve,20));
 const fetches=[];
 window.fetch=(url,init)=>{
  if(String(url).endsWith('/site.json'))return Promise.resolve({ok:true,json:()=>Promise.resolve(manifest)});
  const asked={url:String(url),init,give:null};fetches.push(asked);
  const body=new ReadableStream({start(controller){asked.give=chunk=>controller.enqueue(chunk);
   init.signal.addEventListener('abort',()=>controller.error(new DOMException('stopped','AbortError')));}});
  return Promise.resolve(new Response(body,{headers:{'content-encoding':'gzip'}}));};
 // The page's own Esc, which the bar's must keep from it.
 let pageEsc=0;window.addEventListener('keydown',event=>{if(event.key==='Escape')pageEsc++;});
 const bar=document.getElementById('page-load-bar'),cancel=document.getElementById('page-load-cancel');
 const state=()=>({shown:document.getElementById('page-load').checkVisibility(),name:document.getElementById('page-load-name').textContent,
  status:document.getElementById('page-load-status').textContent,now:bar.getAttribute('aria-valuenow'),indeterminate:bar.classList.contains('indeterminate'),
  cancel:cancel.checkVisibility()?cancel.textContent:null,focus:document.activeElement.id||document.activeElement.tagName,
  describes:cancel.getAttribute('aria-describedby')});
 const choose=(licence,extra={})=>{document.getElementById('licence-switch').click();
  const link=document.querySelector('#licence-menu a[data-licence="'+licence+'"]'),event=new MouseEvent('click',{bubbles:true,cancelable:true,...extra});
  // A click the switcher leaves to the browser is stopped here, after it, so nothing opens.
  let left=null;const after=e=>{left=!e.defaultPrevented;e.preventDefault();};document.addEventListener('click',after,{once:true});
  link.dispatchEvent(event);document.removeEventListener('click',after);return left;};
 SceneSite.install(__ADDRESS__).then(async()=>{
  try{
   const before=location.href;
   result.own=state();
   result.ctrlLeft=choose('nergui-undur',{ctrlKey:true});result.ctrlFetched=fetches.length;
   result.left=choose('nergui-undur');result.opening=state();
   const first=fetches[0];result.asked=[first.url,first.init.credentials];
   first.give(head);await tick();result.measured=state();
   document.activeElement.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape',bubbles:true,cancelable:true}));await tick();
   result.escaped={...state(),aborted:first.init.signal.aborted,pageEsc,stayed:location.href===before};
   // Cancel does the same, and the bar speaks the reader's language.
   document.querySelector('[data-language="mn"]').click();
   choose('nergui-undur');result.mongolian=state();
   cancel.click();await tick();result.cancelled={...state(),aborted:fetches[1].init.signal.aborted,stayed:location.href===before};
  }catch(error){result.error=String(error&&error.stack||error);}
  finish();
 });
})();
"""


def test_choosing_another_licence_shows_its_load_bar_which_esc_or_cancel_stops(tmp_path):
    browser = require_browser("the licence switcher's load bar")
    scene = _licence("Nudengiin Khar", NKH_MN, padding=0)
    next_page = render_scene_html(_licence("Nergui Undur", NU_MN))
    size = len(next_page.encode("utf8"))
    head = next_page[:30_000]
    checks = (
        SWITCH_CHECKS.replace("__MANIFEST__", json.dumps(_manifest(), ensure_ascii=False))
        .replace("__ADDRESS__", json.dumps("http://mining.example/nudengiin-khar/"))
        # The first 30,000 characters of the next page: its head, giving its size, and more.
        .replace("__HEAD__", json.dumps(head, ensure_ascii=False).replace("</", "<\\/"))
    )
    page = before_first_draw(render_scene_html(scene), checks)
    result = browser_result(browser, tmp_path, page, "switch-result", budget_ms=5000, timeout=90)
    assert "error" not in result, result["error"]
    # The page's own bar has gone; a click asking for a new tab is the browser's to follow.
    assert result["own"]["shown"] is False
    assert (result["ctrlLeft"], result["ctrlFetched"]) == (True, 0)
    # Choosing Nergui Undur fetches its page with the page's credentials and shows its bar,
    # without a share until the page's head gives its size, Cancel focused and described by it.
    assert result["left"] is False
    assert result["asked"] == ["http://mining.example/nergui-undur/", "same-origin"]
    assert result["opening"] == {
        "shown": True, "name": "Opening Nergui Undur…", "status": "", "now": None,
        "indeterminate": True, "cancel": "Cancel", "focus": "page-load-cancel",
        "describes": "page-load-name",
    }  # fmt: skip
    percent = str(int(len(head.encode("utf8")) / size * 100))
    assert {key: result["measured"][key] for key in ("status", "now", "indeterminate")} == {
        "status": f"{percent} %",
        "now": percent,
        "indeterminate": False,
    }
    # Esc stops the fetch, gives the focus back to the arrow and goes no further than the bar;
    # the page stays as it was.
    escaped = result["escaped"]
    assert (escaped["shown"], escaped["focus"], escaped["aborted"]) == (
        False, "licence-switch", True,
    )  # fmt: skip
    assert (escaped["pageEsc"], escaped["stayed"]) == (0, True)
    assert result["mongolian"]["name"] == f"{NU_MN} нээгдэж байна…"
    assert result["mongolian"]["cancel"] == "Цуцлах"
    cancelled = result["cancelled"]
    assert (cancelled["shown"], cancelled["focus"], cancelled["aborted"], cancelled["stayed"]) == (
        False, "licence-switch", True, True,
    )  # fmt: skip


#: A web server for a folder that serves its HTML as the site's nginx does: compressed with gzip,
#: marked no-cache (kept, but asked about again before each use) with its Last-Modified, and a
#: request giving that back answered 304 Not Modified without a body.
#: It prints its port, logs each request with its status on stderr, and keeps what a page posts
#: in the file its second argument names.
GZIP_SERVER = r"""
import gzip, io, os, sys
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer


class Handler(SimpleHTTPRequestHandler):
    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        with open(sys.argv[2] + ".partial", "wb") as out:
            out.write(body)
        os.replace(sys.argv[2] + ".partial", sys.argv[2])
        self.send_response(204)
        self.end_headers()

    def send_head(self):
        path = self.translate_path(self.path)
        if os.path.isdir(path) and self.path.endswith("/"):
            path = os.path.join(path, "index.html")
        if not path.endswith(".html") or not os.path.isfile(path):
            return super().send_head()
        stamp = self.date_time_string(int(os.stat(path).st_mtime))
        if self.headers.get("If-Modified-Since") == stamp:
            self.send_response(304)
            self.end_headers()
            return None
        with open(path, "rb") as source:
            body = gzip.compress(source.read(), 2)
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Encoding", "gzip")
        self.send_header("Vary", "Accept-Encoding")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Last-Modified", stamp)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        return io.BytesIO(body)


server = ThreadingHTTPServer(("127.0.0.1", 0), partial(Handler, directory=sys.argv[1]))
print(f"port {server.server_address[1]}", flush=True)
server.serve_forever()
"""


@contextlib.contextmanager
def _served(folder: Path, log: Path, posted: Path) -> Iterator[str]:
    """The address of ``folder`` served on this machine's loopback address by ``GZIP_SERVER``,
    in a process of its own (the suite keeps sockets out of its own process), its requests
    logged to ``log`` and what a page posts kept in ``posted``."""

    script = log.with_name("gzip_server.py")
    script.write_text(GZIP_SERVER, encoding="utf8")
    with log.open("w", encoding="utf8") as requests:
        process = subprocess.Popen(
            [sys.executable, "-I", "-u", str(script), str(folder), str(posted)],
            stdout=subprocess.PIPE,
            stderr=requests,
            text=True,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
        try:
            assert process.stdout is not None
            port = re.search(r"port (\d+)", process.stdout.readline())
            assert port, "the local web server did not start"
            yield f"http://127.0.0.1:{port[1]}"
        finally:
            process.terminate()
            process.wait(timeout=10)


# On the page left: once the site's licences are known, Nergui Undur is chosen from the menu, and
# each share of its page read is kept for the page opened to report.
LEAVE_CHECKS = r"""
SceneSite.ready.then(found=>{
 const log=[],keep=()=>sessionStorage.setItem('switch-log',JSON.stringify(log));
 const bar=document.getElementById('page-load-bar'),read=SceneLoading.read;
 SceneLoading.read=share=>{read(share);log.push({share,now:bar.getAttribute('aria-valuenow'),name:document.getElementById('page-load-name').textContent});keep();};
 document.getElementById('licence-switch').click();
 document.querySelector('#licence-menu a[data-licence="nergui-undur"]').click();
 log.push({licences:found.length,shown:document.getElementById('page-load').checkVisibility()});keep();
});
"""
# On the page opened: the shares its own parts reported, and, once it has loaded, what the page
# left kept, where the page is, whether its bar has gone and what its own navigation fetched,
# posted to the server: headless Chrome's --dump-dom does not follow a navigation.
ARRIVE_PROBE = r"""<script>
(() => {
 const marks=[],read=SceneLoading.read;SceneLoading.read=share=>{read(share);marks.push(share);};
 window.addEventListener('load',()=>setTimeout(()=>{
  const navigation=performance.getEntriesByType('navigation')[0];
  const result={left:JSON.parse(sessionStorage.getItem('switch-log')||'null'),marks,path:location.pathname,
   shownAfter:document.getElementById('page-load').checkVisibility(),transfer:navigation.transferSize,body:navigation.encodedBodySize};
  fetch('/result',{method:'POST',body:JSON.stringify(result)});
 },50));
})();
</script>"""


def test_the_next_licence_is_measured_as_it_arrives_and_then_opened_from_the_browsers_copy(
    tmp_path, monkeypatch
):
    """Served as the site serves it, compressed: the page left shows the share of the next
    licence's page read, by the size the page gives, up to the whole; the browser then opens the
    page from the copy it kept, asking the server only whether it changed, so the page crosses the
    network once; and the page opened counts its own parts and drops its bar once drawn."""

    browser = require_browser("opening another licence from a served view")
    monkeypatch.setattr(scene_browser, "DATA_PART_CHARS", 50_000)
    site = tmp_path / "site"
    for licence, scene, page in (
        ("nudengiin-khar", _licence("Nudengiin Khar", NKH_MN, padding=0), None),
        ("nergui-undur", _licence("Nergui Undur", NU_MN, padding=200_000), ARRIVE_PROBE),
    ):
        text = render_scene_html(scene)
        if page is None:
            text = before_first_draw(text, LEAVE_CHECKS)
        else:
            text = text.replace("\n<canvas", page + "\n<canvas", 1)
        (site / licence).mkdir(parents=True)
        (site / licence / "index.html").write_bytes(text.encode("utf8"))
    (site / "site.json").write_text(json.dumps(_manifest(), ensure_ascii=False), encoding="utf8")
    log, posted = tmp_path / "requests.log", tmp_path / "result.json"
    with _served(site, log, posted) as address:
        # Without --dump-dom the browser stays open until it is stopped, once the page opened
        # has posted what it found. The view is asked for English by its link, and the next
        # licence's page opens in the language the reader then has.
        chrome = subprocess.Popen(
            command(browser, f"{address}/nudengiin-khar/#v=1&l=en", profile=tmp_path / "browser"),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
        try:
            deadline = time.monotonic() + 90
            while not posted.exists() and chrome.poll() is None and time.monotonic() < deadline:
                time.sleep(0.1)
        finally:
            chrome.terminate()
            chrome.wait(timeout=30)
    assert posted.exists(), log.read_text(encoding="utf8")
    result = json.loads(posted.read_text(encoding="utf8"))
    # The page left knew both licences and showed the bar as it fetched the next page, its share
    # rising to the whole page by the size the page gives, not the compressed length the server
    # sent.
    chosen, *reads = result["left"]
    assert chosen == {"licences": 2, "shown": True}
    shares = [step["share"] for step in reads]
    assert reads and shares == sorted(shares) and shares[-1] == 1, reads
    assert reads[-1]["now"] == "100" and {step["name"] for step in reads} == {
        "Opening Nergui Undur…"
    }
    # Then the page opened, counted its own parts and dropped its bar once drawn.
    assert result["path"] == "/nergui-undur/" and result["shownAfter"] is False
    assert len(result["marks"]) >= 4 and result["marks"] == sorted(result["marks"])
    # Its body crossed the network once: the server sent it in full to the fetch alone, and the
    # navigation took the browser's copy, at most after a 304.
    statuses = re.findall(r'"GET /nergui-undur/ HTTP/1\.1" (\d{3})', log.read_text(encoding="utf8"))
    assert statuses.count("200") == 1 and set(statuses) <= {"200", "304"}, statuses
    assert result["transfer"] < result["body"], result
