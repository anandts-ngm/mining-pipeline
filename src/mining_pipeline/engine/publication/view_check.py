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
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, Any

from mining_pipeline.engine.publication.headless import (
    ERRORS,
    collecting,
    dumped,
    find_browser,
    launch,
    served,
    stage,
)

if TYPE_CHECKING:
    from mining_pipeline.engine.publication.web_site import SealedView

__all__ = ["CHECK_PAGE", "check_view"]

#: The page the view's copy is opened in, beside the licence's folder.
CHECK_PAGE = "view-check.html"
#: How a page tells that the browser gives it no WebGL 2 (``scene_page.ts``): its notice carries
#: ``data-missing="webgl2"``, whatever language the reader reads it in. A view sealed before the
#: notice carried it opens in English in a fresh browser profile and is known by its words.
_NO_WEBGL = '[data-missing="webgl2"]:not([hidden])'
_NO_WEBGL_WORDS = "This view needs WebGL 2"
#: The size of the window the view is opened in.
WINDOW = (1600, 1000)


def _check_page(licence: str, settle_ms: int) -> str:
    return f"""<!doctype html><html><body style="margin:0">
<iframe id="view" src="{html.escape(licence)}/" style="width:1600px;height:1000px;border:0"></iframe>
<pre id="result"></pre>
<script>
const frame = document.getElementById("view");
frame.addEventListener("load", () => setTimeout(() => {{
  const w = frame.contentWindow, d = frame.contentDocument, out = {{}};
  out.errors = (w.{ERRORS} || []).slice(0, 50);
  out.webgl = !(d.querySelector({json.dumps(_NO_WEBGL)}) || (d.body && d.body.innerText.includes({json.dumps(_NO_WEBGL_WORDS)})));
  out.text = d.body ? d.body.innerText.trim().length : 0;
  const canvas = d.querySelector("canvas");
  out.canvas = canvas ? [canvas.width, canvas.height] : null;
  out.controls = [...d.querySelectorAll("button")].map(b => b.textContent.trim() || (b.getAttribute("aria-label") || "").trim()).filter(Boolean);
  document.getElementById("result").textContent = JSON.stringify(out);
}}, {int(settle_ms)}));
</script></body></html>"""


def _stage(view: SealedView, root: Path, licence: str) -> None:
    folder = root / licence
    stage(((item.source, item.name) for item in view.files), folder)
    page = folder / "index.html"
    text = page.read_text(encoding="utf-8", errors="surrogateescape")
    page.write_text(collecting(text), encoding="utf-8", errors="surrogateescape")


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
        with served(root) as base:
            result = launch(
                browser, f"{base}/{CHECK_PAGE}", profile=root / "profile", window=WINDOW,
                budget_ms=budget_ms, timeout=timeout,
            )  # fmt: skip
            found = dumped(result, "result")
            if found is None:
                return {
                    "checked": True,
                    "ok": False,
                    "browser": browser,
                    "errors": ["the page did not finish loading in the browser"],
                    "stderr": result.stderr.decode("utf8", "replace")[-1500:],
                }
            if screenshot is not None:
                screenshot = Path(screenshot).resolve()
                screenshot.parent.mkdir(parents=True, exist_ok=True)
                launch(
                    browser, f"{base}/{licence}/", profile=root / "profile-shot", window=WINDOW,
                    budget_ms=budget_ms, timeout=timeout, extra=(f"--screenshot={screenshot}",),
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
