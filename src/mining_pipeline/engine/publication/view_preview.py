"""Preview a 3-D view with the viewer as it is being written (``mining-pipeline site preview``).

A view's page is served on this machine with the viewer's code as the working tree holds it,
and drawn again whenever that code changes. A changed TypeScript file is compiled (``npm run
build``); a changed compiled script, or a change to the page's template, its colours, the drill
holes' style or the glossary (:data:`PAGE_CODE`), draws the page again; the open browser then
opens it again with its camera, layers and panel as they were (``scene_page``'s ``reopen``). The
view's scene is read once, as a reissue reads it (``scene_reissue``), and never changes: a change
to how a scene is built needs ``interpretation.scene``. The preview writes into no run, seals
nothing and publishes nothing; it serves only this machine (127.0.0.1).
"""

from __future__ import annotations

import importlib
import mimetypes
import shutil
import subprocess
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import NamedTuple
from urllib.parse import quote, unquote, urlsplit

from mining_pipeline.engine.publication.view_frames import FIRST_DRAW

#: The modules the page's code comes from besides its scripts (``scene_browser.scene_page``),
#: reloaded in this order, each after the ones it reads.
PAGE_CODE = (
    "mining_pipeline.products.color_ramps",
    "mining_pipeline.products.drill_style",
    "mining_pipeline.products.glossary",
    "mining_pipeline.products.scene_browser",
)
#: Where the open page hears that it was drawn again, or that its code would not build.
EVENTS = "/__preview/events"
#: How often the viewer's files are looked at, and how long a change is let settle (the compiler
#: writes many scripts) before the page is drawn again, in seconds.
POLL_S = 0.25
SETTLE_S = 0.2
#: How often an open page is sent a comment while nothing changes, so the connection is kept.
KEEP_ALIVE_S = 15.0

#: What the preview puts in front of the page's first frame: the page listens for a new drawing
#: and opens itself again on it; a failed build is shown at the top of the page until it builds.
_LISTEN = """(()=>{const drawn=__VERSION__;
 const say=text=>{let note=document.getElementById('preview-note');
  if(!text){note?.remove();return;}
  if(!note){note=document.createElement('pre');note.id='preview-note';note.style.cssText='position:fixed;left:50%;top:8px;transform:translateX(-50%);z-index:2147483647;max-width:80vw;max-height:40vh;overflow:auto;margin:0;padding:6px 10px;border-radius:4px;background:#ac2f33;color:#fff;font:12px/1.4 monospace;white-space:pre-wrap';document.body.append(note);}
  note.textContent=text;};
 const events=new EventSource('__EVENTS__');
 events.addEventListener('drawn',event=>{if(Number(event.data)!==drawn){events.close();reopen();}});
 events.addEventListener('failed',event=>say(event.data));
})();
"""


def preview_page(view: Path) -> Path:
    """The page to preview: ``view`` itself where it is a page, else the one 3-D view page of the
    folder, of its ``scientific`` folder, or of the finished run it is."""

    from mining_pipeline.engine.workflows.scene_reissue import PAGE, source_page

    view = Path(view)
    if view.is_file():
        return view
    for folder in (view, *sorted(view.glob("phases/*/scientific"))):
        if any(folder.glob(PAGE)):
            return source_page(folder)
    raise ValueError(f"{view} holds no 3-D view page ({PAGE})")


def _repository() -> Path | None:
    """The checkout the viewer is being written in, where its TypeScript compiles; None for an
    installed package."""

    root = Path(__file__).resolve().parents[4]
    return root if (root / "tsconfig.json").is_file() else None


def _stamps(paths) -> dict[Path, int]:
    return {path: path.stat().st_mtime_ns for path in paths if path.exists()}


class Files(NamedTuple):
    """When each file a page is drawn from was last written (:meth:`Preview.files`)."""

    sources: dict[Path, int]
    drawn: dict[Path, int]


class Preview:
    """One view's page, drawn with the viewer's code as it is now and again as it changes."""

    def __init__(self, page: Path, folder: Path) -> None:
        from mining_pipeline.engine.workflows.drill_logs import carried_scene
        from mining_pipeline.products import scene_browser
        from mining_pipeline.products.scene_assets import transported_scene

        self.name = page.name
        self.folder = Path(folder)
        self.folder.mkdir(parents=True, exist_ok=True)
        scene, _original, _linked = carried_scene(page, self.folder)
        self.data = scene_browser.scene_page_data(transported_scene(self.folder / page.name, scene))
        self.version = 0
        self.failure: str | None = None
        self.page = b""
        self.changed = threading.Condition()
        self._state = 0
        self.draw()

    def wait(self, seen: int, timeout: float) -> int:
        """A count that moves whenever the page is drawn again or its build fails or recovers:
        at once where it is no longer ``seen``, else once it moves or ``timeout`` passes."""

        with self.changed:
            if self._state == seen:
                self.changed.wait(timeout)
            return self._state

    def close(self) -> None:
        """Let every open page's events end, once the preview is stopped."""

        self._moved()

    def _moved(self) -> None:
        with self.changed:
            self._state += 1
            self.changed.notify_all()

    def answer(self, path: str) -> tuple[HTTPStatus, dict[str, str], bytes]:
        """The answer to a request for ``path`` (as the address writes it): the page, a file beside
        it, or nothing outside the folder it was prepared in."""

        path = unquote(path)
        if path == "/":
            return HTTPStatus.FOUND, {"Location": "/" + quote(self.name)}, b""
        if path == "/" + self.name:
            return HTTPStatus.OK, {"Content-Type": "text/html; charset=utf-8"}, self.page
        root = self.folder.resolve()
        target = (root / path.lstrip("/")).resolve()
        if not target.is_relative_to(root) or not target.is_file():
            return HTTPStatus.NOT_FOUND, {"Content-Type": "text/plain"}, b"not found"
        kind = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        return HTTPStatus.OK, {"Content-Type": kind}, target.read_bytes()

    def events(self, stop: threading.Event):
        """What the open page hears, until ``stop`` is set: on opening and on every change, the
        version of the page last drawn (``drawn``) and why the code would not build or draw
        (``failed``, empty once it does); while nothing changes, a comment now and then."""

        state = -1
        while not stop.is_set():
            seen, state = state, self.wait(state, KEEP_ALIVE_S)
            if stop.is_set():
                return
            if state == seen:
                yield b": still here\n\n"
                continue
            lines = (self.failure or "").splitlines() or [""]
            failed = "".join(f"data: {line}\n" for line in lines)
            yield f"event: drawn\ndata: {self.version}\n\nevent: failed\n{failed}\n".encode()

    def draw(self, *, reload: bool = False) -> bool:
        """Draw the page again with the code as it is, reloading :data:`PAGE_CODE` first where
        ``reload``; the page drawn before is kept where this fails."""

        try:
            if reload:
                for name in PAGE_CODE:
                    importlib.reload(importlib.import_module(name))
            scene_browser = importlib.import_module("mining_pipeline.products.scene_browser")
            text = scene_browser.scene_page(self.data)
            if text.count(FIRST_DRAW) != 1:
                raise ValueError("the page drawn has no first frame to listen before")
            listen = _LISTEN.replace("__VERSION__", str(self.version + 1)).replace(
                "__EVENTS__", EVENTS
            )
            self.page = text.replace(FIRST_DRAW, listen + FIRST_DRAW).encode("utf-8")
        except Exception as exc:  # noqa: BLE001 - the preview shows any failure and keeps going
            self.failure = f"The page could not be drawn again: {type(exc).__name__}: {exc}"
            self._moved()
            return False
        self.version += 1
        self.failure = None
        self._moved()
        return True

    def compile(self, repository: Path) -> bool:
        """Compile the viewer's TypeScript as ``npm run build`` does; its errors are shown on the
        page, whose scripts stay as they were (the compiler writes none while any is wrong)."""

        npm = shutil.which("npm")
        if npm is None:
            self.failure = "npm is not on this machine's path, so the TypeScript is not compiled"
            self._moved()
            return False
        done = subprocess.run(
            [npm, "run", "--silent", "build"],
            cwd=repository,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        if done.returncode != 0:
            self.failure = (
                "The viewer's TypeScript did not compile:\n" + (done.stdout + done.stderr).strip()
            )
            self._moved()
            return False
        if self.failure is not None and self.failure.startswith("The viewer's TypeScript"):
            self.failure = None
            self._moved()
        return True

    def files(self) -> Files:
        """When each file the page is drawn from was last written: the viewer's TypeScript, and
        what the page is drawn from, its compiled scripts and :data:`PAGE_CODE`."""

        viewer = importlib.import_module("mining_pipeline.products.scene_browser").VIEWER
        modules = [Path(importlib.import_module(name).__file__ or "") for name in PAGE_CODE]
        return Files(_stamps(viewer.glob("*.ts")), _stamps([*viewer.glob("*.js"), *modules]))

    def refresh(self, seen: Files, repository: Path | None = None) -> Files:
        """Compile the TypeScript where it changed since ``seen`` and ``repository`` is given, and
        draw the page again where what it is drawn from changed, reloading :data:`PAGE_CODE`
        where any of it changed; return the files as they now are."""

        now = self.files()
        if now == seen:
            return now
        # The compiler writes many scripts, and an editor may write a file in more than one go.
        time.sleep(SETTLE_S)
        if repository is not None and self.files().sources != seen.sources:
            self.compile(repository)
        now = self.files()
        if now.drawn != seen.drawn:
            python = [path for path in now.drawn if path.suffix == ".py"]
            self.draw(reload=any(now.drawn.get(path) != seen.drawn.get(path) for path in python))
        return now

    def watch(self, stop: threading.Event, repository: Path | None = None) -> None:
        """Draw the page again as its files change (:meth:`refresh`), until ``stop`` is set."""

        seen = self.files()
        while not stop.wait(POLL_S):
            seen = self.refresh(seen, repository)


def server(preview: Preview, stop: threading.Event, port: int = 0) -> ThreadingHTTPServer:
    """The preview's server on 127.0.0.1 at ``port`` (any free one for 0): what
    :meth:`Preview.answer` answers, and :meth:`Preview.events` until ``stop`` is set."""

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):  # noqa: A002 - the base class names it so
            pass

        def do_GET(self):  # noqa: N802 - the base class names it so
            path = urlsplit(self.path).path
            try:
                if path == EVENTS:
                    self.send_response(HTTPStatus.OK)
                    self.send_header("Content-Type", "text/event-stream")
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    for chunk in preview.events(stop):
                        self.wfile.write(chunk)
                        self.wfile.flush()
                    return
                status, headers, body = preview.answer(path)
                self.send_response(status)
                for name, value in {**headers, "Content-Length": str(len(body))}.items():
                    self.send_header(name, value)
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)
            except BrokenPipeError, ConnectionResetError, ConnectionAbortedError:
                return

    served = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    served.daemon_threads = True
    return served


def serve(view: Path, folder: Path, *, port: int = 0, compile_typescript: bool = True, ready=None):
    """Serve the preview of ``view`` from ``folder`` until interrupted; ``ready`` is told the
    page's address once it is served."""

    preview = Preview(preview_page(view), folder)
    stop = threading.Event()
    served = server(preview, stop, port)
    repository = _repository() if compile_typescript else None
    threading.Thread(target=preview.watch, args=(stop, repository), daemon=True).start()
    if ready is not None:
        ready(f"http://127.0.0.1:{served.server_address[1]}/{quote(preview.name)}")
    try:
        served.serve_forever(poll_interval=0.25)
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        preview.close()
        served.server_close()
