"""Load a sealed 3-D view in a headless browser before it is published, and report what broke.

A view that loads on the workstation can still fail in a browser: a script error, WebGL that a
machine cannot give, a page that draws nothing. ``check_view`` copies the view's sealed files into
a temporary folder at the licence's path, serves them over HTTP on this machine only, opens them in
headless Chrome or Edge with software WebGL (SwiftShader, so the result does not depend on the
graphics driver) and reads back what the page did: every error it raised, whether WebGL ran,
the size of the canvas it drew on and the controls of its toolbar, each by its words or, for an
icon button, by the name it gives a screen reader. ``site publish`` runs it before
anything is copied to the server and refuses a view that fails. A static page (an area ranking's)
is checked the same way for errors and for having loaded at all, not for WebGL or a canvas.

The copy, not the run, is changed: a short script is put at the top of the copied page so the
errors of the page's own first moments are caught as well as later ones.
"""

from __future__ import annotations

import html
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from mining_pipeline.engine.publication.web_site import SealedView

__all__ = ["CHECK_PAGE", "check_view", "find_browser"]

#: The browsers looked for, in order, after ``CHROME_BIN``.
_COMMANDS = ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser")
_WINDOWS_BROWSERS = (
    "C:/Program Files/Google/Chrome/Application/chrome.exe",
    "C:/Program Files (x86)/Google/Chrome/Application/chrome.exe",
    "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe",
    "C:/Program Files/Microsoft/Edge/Application/msedge.exe",
)
#: The page the view's copy is opened in, beside the licence's folder.
CHECK_PAGE = "view-check.html"
#: What the page says when the browser gives it no WebGL (``scene_page.ts``).
_NO_WEBGL = "WebGL is not available"
_COLLECTOR = (
    "<script>window.__viewCheckErrors=[];"
    "addEventListener('error',e=>__viewCheckErrors.push('error: '+(e.message||e.type)));"
    "addEventListener('unhandledrejection',e=>__viewCheckErrors.push('rejection: '+"
    "((e.reason&&(e.reason.message||e.reason))||'unknown')));"
    "(()=>{const c=console.error;console.error=(...a)=>{__viewCheckErrors.push('console.error: '+"
    "a.map(String).join(' '));c.apply(console,a);};})();</script>"
)


def find_browser() -> str | None:
    """Chrome or Edge to check a view with: ``CHROME_BIN`` where set (a path or a command),
    else the first found of Chrome, Chromium and, on Windows, Chrome or Edge where they install."""

    configured = os.environ.get("CHROME_BIN")
    if configured:
        if Path(configured).is_file():
            return configured
        resolved = shutil.which(configured)
        if resolved and Path(resolved).is_file():
            return resolved
        raise ValueError(f"CHROME_BIN does not name an available browser executable: {configured}")
    candidates = [shutil.which(command) for command in _COMMANDS] + list(_WINDOWS_BROWSERS)
    return next((path for path in candidates if path and Path(path).is_file()), None)


def _check_page(licence: str, settle_ms: int) -> str:
    return f"""<!doctype html><html><body style="margin:0">
<iframe id="view" src="{html.escape(licence)}/" style="width:1600px;height:1000px;border:0"></iframe>
<pre id="result"></pre>
<script>
const frame = document.getElementById("view");
frame.addEventListener("load", () => setTimeout(() => {{
  const w = frame.contentWindow, d = frame.contentDocument, out = {{}};
  out.errors = (w.__viewCheckErrors || []).slice(0, 50);
  out.webgl = !(d.body && d.body.innerText.includes({json.dumps(_NO_WEBGL)}));
  out.text = d.body ? d.body.innerText.trim().length : 0;
  const canvas = d.querySelector("canvas");
  out.canvas = canvas ? [canvas.width, canvas.height] : null;
  out.controls = [...d.querySelectorAll("button")].map(b => b.textContent.trim() || (b.getAttribute("aria-label") || "").trim()).filter(Boolean);
  document.getElementById("result").textContent = JSON.stringify(out);
}}, {int(settle_ms)}));
</script></body></html>"""


@contextmanager
def _served(folder: Path) -> Iterator[str]:
    """The address of ``folder`` served on this machine's loopback address only, by a web server
    in a process of its own (the test suite keeps sockets out of its own process)."""

    process = subprocess.Popen(
        [sys.executable, "-u", "-m", "http.server", "0", "--bind", "127.0.0.1"],
        cwd=folder,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
    )
    try:
        line = process.stdout.readline() if process.stdout else ""
        port = re.search(r"port (\d+)", line)
        if not port:
            raise RuntimeError(f"the local web server for the view check did not start: {line!r}")
        yield f"http://127.0.0.1:{port.group(1)}"
    finally:
        process.terminate()
        process.wait(timeout=10)


def _stage(view: SealedView, root: Path, licence: str) -> None:
    folder = root / licence
    for item in view.files:
        target = folder / item.name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(item.source, target)
    page = folder / "index.html"
    text = page.read_text(encoding="utf-8", errors="surrogateescape")
    head = re.search(r"<head[^>]*>", text, re.IGNORECASE)
    at = head.end() if head else 0
    page.write_text(text[:at] + _COLLECTOR + text[at:], encoding="utf-8", errors="surrogateescape")


def _browse(browser: str, url: str, profile: Path, budget_ms: int, timeout: float, *extra: str):
    return subprocess.run(
        [
            browser,
            "--headless=new",
            "--no-first-run",
            "--disable-background-networking",
            "--disable-gpu-sandbox",
            "--use-angle=swiftshader",
            "--enable-unsafe-swiftshader",
            f"--user-data-dir={profile}",
            "--window-size=1600,1000",
            f"--virtual-time-budget={int(budget_ms)}",
            *extra,
            url,
        ],
        capture_output=True,
        timeout=timeout,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        check=False,
    )


def check_view(
    view: SealedView,
    licence: str,
    *,
    scene: bool = True,
    browser: str | None = None,
    screenshot: Path | None = None,
    budget_ms: int = 40_000,
    settle_ms: int = 8_000,
    timeout: float = 300,
) -> dict[str, Any]:
    """Open ``view`` as the site would serve it at ``/<licence>/`` and report what it did.

    ``licence`` is the page's path on the site below its root (``ranking/<name>`` for a page of
    the rankings' shelf). ``ok`` is true where the page raised no error and, for a 3-D view
    (``scene``), had WebGL and drew on a canvas of some size, or, for a static page, shows text.
    With ``screenshot`` the page is also saved as a PNG of 1600 x 1000 pixels. Without a browser
    the report says the view was not checked (``checked`` false) and why.
    """

    browser = browser or find_browser()
    if browser is None:
        return {"checked": False, "ok": None, "reason": "no Chrome or Edge on this machine"}
    with tempfile.TemporaryDirectory(prefix="view-check-") as temporary:
        root = Path(temporary)
        _stage(view, root, licence)
        (root / CHECK_PAGE).write_text(_check_page(licence, settle_ms), encoding="utf-8")
        with _served(root) as base:
            result = _browse(
                browser, f"{base}/{CHECK_PAGE}", root / "profile", budget_ms, timeout, "--dump-dom"
            )
            match = re.search(
                r'<pre id="result">(.*?)</pre>', result.stdout.decode("utf8", "replace"), re.S
            )
            if result.returncode != 0 or not match or not match.group(1).strip():
                return {
                    "checked": True,
                    "ok": False,
                    "browser": browser,
                    "errors": ["the page did not finish loading in the browser"],
                    "stderr": result.stderr.decode("utf8", "replace")[-1500:],
                }
            found = json.loads(html.unescape(match.group(1)))
            if screenshot is not None:
                screenshot = Path(screenshot).resolve()
                screenshot.parent.mkdir(parents=True, exist_ok=True)
                _browse(
                    browser, f"{base}/{licence}/", root / "profile-shot", budget_ms, timeout,
                    f"--screenshot={screenshot}",
                )  # fmt: skip
    canvas = found.get("canvas")
    drew = bool(canvas) and all(int(side) > 0 for side in canvas)
    shown = drew and bool(found.get("webgl")) if scene else bool(found.get("text"))
    report = {
        "checked": True,
        "ok": not found.get("errors") and shown,
        "browser": browser,
        "errors": found.get("errors", []),
        "webgl": bool(found.get("webgl")),
        "canvas": canvas,
        "controls": found.get("controls", []),
        "text": found.get("text", 0),
    }
    if screenshot is not None:
        report["screenshot"] = str(screenshot) if screenshot.is_file() else None
    return report
