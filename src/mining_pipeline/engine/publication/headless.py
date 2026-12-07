"""Open a page in headless Chrome or Edge, collect every error it raises, and read back what it
wrote: the one harness of the view check before publishing (``view_check``), the frame capture
(``view_frames``) and the tests' browser (``tests/helpers/browser``).

A page is put in a folder of its own with the files it loads (``stage``), the error collector at
the top of its head so the errors of its own first moments are caught as well as later ones
(``collecting``), and opened with one command line (``command``, run by ``launch``). The page
writes what it found as JSON into a ``<pre>`` element, which ``--dump-dom`` prints and ``dumped``
reads back.
"""

from __future__ import annotations

import html
import json
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

__all__ = ["ERRORS", "collecting", "command", "dumped", "find_browser", "launch", "served", "stage"]

#: The browsers looked for, in order, after ``CHROME_BIN``.
_COMMANDS = ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser")
_WINDOWS_BROWSERS = (
    "C:/Program Files/Google/Chrome/Application/chrome.exe",
    "C:/Program Files (x86)/Google/Chrome/Application/chrome.exe",
    "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe",
    "C:/Program Files/Microsoft/Edge/Application/msedge.exe",
)
#: The page's global the collector keeps the errors in, each a line of text.
ERRORS = "__pageErrors"
#: Every error a page raises: an uncaught one, a promise rejected with no handler, and what its
#: scripts report through ``console.error``.
_COLLECTOR = (
    f"<script>window.{ERRORS}=[];"
    f"addEventListener('error',e=>{ERRORS}.push('error: '+(e.message||e.type)));"
    f"addEventListener('unhandledrejection',e=>{ERRORS}.push('rejection: '+"
    "((e.reason&&(e.reason.message||e.reason))||'unknown')));"
    f"(()=>{{const c=console.error;console.error=(...a)=>{{{ERRORS}.push('console.error: '+"
    "a.map(String).join(' '));c.apply(console,a);};})();</script>"
)


def find_browser() -> str | None:
    """Chrome or Edge to open a page with: ``CHROME_BIN`` where set (a path or a command), else
    the first found of Chrome, Chromium and, on Windows, Chrome or Edge where they install."""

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


def collecting(text: str, *scripts: str) -> str:
    """The page ``text`` with the error collector at the top of its head, then each of
    ``scripts`` (script bodies), so they run before any script of the page's own."""

    head = re.search(r"<head[^>]*>", text, re.IGNORECASE)
    at = head.end() if head else 0
    first = "".join(f"<script>{script}</script>" for script in scripts if script)
    return text[:at] + _COLLECTOR + first + text[at:]


def stage(files: Iterable[tuple[Path, str]], folder: Path) -> None:
    """Copy each ``(source, name)`` of ``files`` to ``folder / name``."""

    for source, name in files:
        target = folder / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)


def command(
    browser: str,
    url: str,
    *,
    profile: Path,
    window: tuple[int, int] = (900, 700),
    angle: str = "swiftshader",
    budget_ms: int | None = None,
    extra: Iterable[str] = (),
) -> list[str]:
    """The command line that opens ``url`` headless in a fresh ``profile``. ANGLE draws WebGL on
    ``angle``: ``swiftshader``, the software renderer, draws alike on every machine; ``d3d11``
    on the machine's own adapter, as a reader's browser does. ``budget_ms`` is the virtual time
    the page is given before the browser stops it (none: it runs until it is stopped)."""

    drawing = (
        ["--use-angle=swiftshader", "--enable-unsafe-swiftshader"]
        if angle == "swiftshader"
        else [f"--use-angle={angle}", "--ignore-gpu-blocklist"]
    )
    budget = [] if budget_ms is None else [f"--virtual-time-budget={int(budget_ms)}"]
    return [
        browser,
        "--headless=new",
        "--no-sandbox",
        "--disable-gpu-sandbox",
        "--no-first-run",
        "--disable-background-networking",
        "--hide-scrollbars",
        *drawing,
        f"--user-data-dir={profile}",
        f"--window-size={window[0]},{window[1]}",
        *budget,
        *extra,
        url,
    ]


def launch(
    browser: str,
    url: str,
    *,
    profile: Path,
    window: tuple[int, int] = (900, 700),
    angle: str = "swiftshader",
    budget_ms: int = 3000,
    timeout: float = 50,
    extra: Iterable[str] = ("--dump-dom",),
) -> subprocess.CompletedProcess[bytes]:
    """Open ``url`` (:func:`command`) and wait for the browser to finish; by default it prints the
    page's document as it stands once the budget is spent."""

    return subprocess.run(
        command(
            browser,
            url,
            profile=profile,
            window=window,
            angle=angle,
            budget_ms=budget_ms,
            extra=extra,
        ),  # fmt: skip
        capture_output=True,
        timeout=timeout,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        check=False,
    )


def dumped(result: subprocess.CompletedProcess[bytes], element: str) -> Any | None:
    """The JSON the page wrote into ``<pre id=element>``, from the document the browser printed;
    none where the browser failed or the page wrote nothing there."""

    found = re.search(
        rf'<pre id="{re.escape(element)}">(.*?)</pre>',
        result.stdout.decode("utf8", "replace"),
        re.S,
    )
    if result.returncode != 0 or not found or not found.group(1).strip():
        return None
    return json.loads(html.unescape(found.group(1)))


@contextmanager
def served(folder: Path) -> Iterator[str]:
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
            raise RuntimeError(f"the local web server did not start: {line!r}")
        yield f"http://127.0.0.1:{port.group(1)}"
    finally:
        process.terminate()
        process.wait(timeout=10)
