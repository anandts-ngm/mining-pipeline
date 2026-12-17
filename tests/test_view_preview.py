"""The preview of a 3-D view (``mining-pipeline site preview``) serves the view's page with the
viewer's code as it is, draws it again when that code changes and tells the open page, which
opens again as it was; the view's scene never changes."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import threading
from http import HTTPStatus
from pathlib import Path

import pytest

from mining_pipeline.core.datasets.fingerprints import sha256_value
from mining_pipeline.core.datasets.scene_transport import read_scene_payload
from mining_pipeline.engine.publication import view_preview
from mining_pipeline.engine.publication.view_frames import FIRST_DRAW
from mining_pipeline.products import scene_browser
from mining_pipeline.products.scene_assets import write_scene_document
from tests.helpers.browser import before_first_draw, browser_result, require_browser
from tests.helpers.scenes import _scene


@pytest.fixture
def preview(tmp_path, monkeypatch):
    """A view's preview, its viewer a copy the test may change."""

    viewer = tmp_path / "viewer"
    shutil.copytree(scene_browser.VIEWER, viewer, ignore=shutil.ignore_patterns("*.ts"))
    monkeypatch.setattr(scene_browser, "VIEWER", viewer)
    monkeypatch.setattr(view_preview, "SETTLE_S", 0.0)
    page = write_scene_document(tmp_path / "run" / "Area_3D_View.html", _scene())
    shown = view_preview.Preview(view_preview.preview_page(page.parent), tmp_path / "served")
    yield shown, page, viewer
    shown.close()


def _heard(shown: view_preview.Preview, seen: int) -> tuple[str, str]:
    """The version and failure the open page hears once the preview has moved past ``seen``."""

    state = shown.wait(seen, 10)
    assert state != seen, "the preview did not move"
    stop = threading.Event()
    chunk = next(shown.events(stop)).decode("utf-8")
    stop.set()
    drawn = re.search(r"event: drawn\ndata: (\d+)\n", chunk)
    failed = re.search(r"event: failed\n((?:data: .*\n)+)", chunk)
    assert drawn and failed, chunk
    return drawn[1], "\n".join(line[6:] for line in failed[1].splitlines())


def test_the_preview_serves_the_views_scene_with_todays_viewer(preview, tmp_path):
    """The page served holds the view's scene as the view holds it and listens, before its first
    frame, for being drawn again; the files beside it are served and nothing outside them is."""

    shown, page, _viewer = preview
    status, _headers, body = shown.answer("/Area_3D_View.html")
    text = body.decode("utf-8")
    assert status == HTTPStatus.OK
    assert text.index("new EventSource('/__preview/events')") < text.index(FIRST_DRAW)
    copy = shown.folder / "served_copy.html"
    copy.write_text(text, encoding="utf-8")
    assert sha256_value(read_scene_payload(copy)) == sha256_value(read_scene_payload(page))
    assert shown.answer("/") == (HTTPStatus.FOUND, {"Location": "/Area_3D_View.html"}, b"")
    asset = shown.folder / "Scene_Assets" / "part.js"
    asset.parent.mkdir()
    asset.write_bytes(b"part")
    assert shown.answer("/Scene_Assets/part.js")[:3:2] == (HTTPStatus.OK, b"part")
    (tmp_path / "secret.txt").write_text("not served", encoding="utf-8")
    for outside in ("/../secret.txt", "/..%2Fsecret.txt", "/%2e%2e/secret.txt"):
        assert shown.answer(outside)[0] == HTTPStatus.NOT_FOUND


def test_a_changed_viewer_script_draws_the_page_again_and_the_open_page_hears_it(preview):
    shown, _page, viewer = preview
    seen, state = shown.files(), shown.wait(-1, 0)
    assert _heard(shown, -1) == ("1", "")
    assert shown.refresh(seen) == seen
    assert shown.wait(-1, 0) == state
    script = viewer / "scene_toast.js"
    script.write_text(script.read_text(encoding="utf-8") + "\n// changed\n", encoding="utf-8")
    os.utime(script, ns=(seen.drawn[script] + 10**9,) * 2)
    shown.refresh(seen)
    assert _heard(shown, state) == ("2", "")
    assert b"// changed" in shown.answer("/Area_3D_View.html")[2]
    assert b"const drawn=2;" in shown.answer("/Area_3D_View.html")[2]


def test_a_page_that_cannot_be_drawn_keeps_the_last_and_says_why(preview, monkeypatch):
    shown, _page, _viewer = preview
    before = shown.answer("/Area_3D_View.html")
    state = shown.wait(-1, 0)

    def broken(data):
        raise ValueError("the template is broken")

    monkeypatch.setattr(scene_browser, "scene_page", broken)
    assert shown.draw() is False
    version, failure = _heard(shown, state)
    assert version == "1"
    assert "the template is broken" in failure
    assert shown.answer("/Area_3D_View.html") == before
    monkeypatch.undo()
    state = shown.wait(-1, 0)
    assert shown.draw() is True
    assert _heard(shown, state) == ("2", "")


def test_the_page_of_a_run_folder_is_found_in_its_sealed_phase(tmp_path):
    run = tmp_path / "view-r1"
    page = write_scene_document(
        run / "phases" / "11" / "scientific" / "Area_3D_View.html", _scene()
    )
    assert view_preview.preview_page(run) == page
    assert view_preview.preview_page(page) == page
    with pytest.raises(ValueError, match="holds no 3-D view page"):
        view_preview.preview_page(run / "phases")


#: Ahead of the page's scripts: the preview's events as the test sends them. On opening, the page
#: hears the version it was drawn as; ``announce`` sends it another.
EVENTS_STUB = """<script>
window.EventSource=class{constructor(){this.handlers={};window.announce=(name,data)=>this.handlers[name]({data});
 setTimeout(()=>{this.handlers.drawn({data:'1'});this.handlers.failed({data:''});},0);}
 addEventListener(name,handler){this.handlers[name]=handler;} close(){}};
</script>"""
# The heights are stretched and another version announced; opened again, the page reports its
# heights and shows, then clears, a failure the preview sends.
REOPENED = r"""
window.addEventListener('load',()=>setTimeout(()=>{
 const result={};
 const done=()=>{const out=document.createElement('pre');out.id='reopened';out.textContent=JSON.stringify(result);document.body.append(out);};
 try{
  if(window.name){
   window.name='';result.vexag=vexag;
   window.announce('failed','The viewer\'s TypeScript did not compile:\nscene_toast.ts(1,1): error');
   result.note=document.getElementById('preview-note').textContent;
   window.announce('failed','');result.cleared=!document.getElementById('preview-note');
   done();return;
  }
  document.getElementById('vex').value='1.7';document.getElementById('vex').dispatchEvent(new Event('input'));
  window.name='reopened';window.announce('drawn','2');return;
 }catch(e){result.error=String(e&&e.stack||e);}
 done();
},300));
"""


def test_a_page_drawn_again_opens_again_as_the_reader_left_it(preview, tmp_path):
    """Hearing the version it was drawn as, the page stays; hearing another, it opens again by the
    function a lost graphics context opens it by, its controls as the reader left them; a failed
    build is shown at its top until the code builds."""

    browser = require_browser("the preview's page opening again")
    shown, _page, _viewer = preview
    text = shown.answer("/Area_3D_View.html")[2].decode("utf-8")
    page = before_first_draw(text.replace("<head>", "<head>" + EVENTS_STUB, 1), REOPENED)
    result = browser_result(browser, tmp_path, page, "reopened", budget_ms=10000, timeout=60)
    assert "error" not in result, result
    assert result["vexag"] == pytest.approx(1.7), result
    assert result["note"].startswith("The viewer's TypeScript did not compile:\nscene_toast.ts")
    assert result["cleared"] is True, result
    script = (Path(scene_browser.__file__).with_name("viewer") / "scene_page.ts").read_text(
        encoding="utf-8"
    )
    assert "canvas.addEventListener('webglcontextrestored',reopen);" in script


# Run in a process of its own, as the suite keeps sockets out of its own: the page and the
# events the command serves, read over this machine's loopback address.
CLIENT = r"""
import sys, urllib.request
address = sys.argv[1]
page = urllib.request.urlopen(address, timeout=20).read()
print("page", len(page), b"new EventSource" in page, flush=True)
base = address.rsplit("/", 1)[0]
with urllib.request.urlopen(base + "/__preview/events", timeout=20) as stream:
    lines = [stream.readline().decode().rstrip("\n") for _ in range(4)]
print("events", lines, flush=True)
"""


def test_the_command_serves_the_page_and_its_events_on_this_machine(tmp_path):
    page = write_scene_document(tmp_path / "run" / "Area_3D_View.html", _scene())
    environment = {**os.environ, "PYTHONUTF8": "1"}
    no_window = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    command = [sys.executable, "-m", "mining_pipeline.cli", "site", "preview", str(page.parent)]
    server = subprocess.Popen(
        [*command, "--port", "0", "--no-compile"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        env=environment,
        creationflags=no_window,
    )
    try:
        assert server.stdout is not None
        said = ""
        while '"stop"' not in said:
            line = server.stdout.readline()
            assert line, server.stderr.read() if server.stderr else "the preview ended"
            said += line
        address = re.search(r'"address": "([^"]+)"', said)
        assert address and address[1].startswith("http://127.0.0.1:"), said
        client = tmp_path / "client.py"
        client.write_text(CLIENT, encoding="utf-8")
        read = subprocess.run(
            [sys.executable, "-I", str(client), address[1]],
            capture_output=True,
            text=True,
            timeout=60,
            check=True,
            creationflags=no_window,
        )
        assert "page" in read.stdout and " True" in read.stdout, read.stdout
        assert "'event: drawn', 'data: 1', '', 'event: failed'" in read.stdout, read.stdout
    finally:
        server.terminate()
        server.wait(timeout=10)
