"""Execute product JavaScript in Node or a headless Chromium browser.

CI sets ``MINING_PIPELINE_REQUIRE_BROWSER=1`` so a missing runtime fails the test there instead of
skipping it; locally the test is skipped.
"""

from __future__ import annotations

import html
import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
SRC_PRODUCTS = REPOSITORY_ROOT / "src" / "mining_pipeline" / "products"
#: The compiler ``npm ci --ignore-scripts`` installs at the version package.json pins.
TYPESCRIPT = REPOSITORY_ROOT / "node_modules" / "typescript"

#: The statements every rendered scene page ends its start-up with, as tsc prints them in the
#: compiled viewer/scene_page.js. Checks are spliced in front of them so they register before the
#: first frame is drawn.
FIRST_DRAW = "window.addEventListener('resize', draw);\n    draw();"


def _unavailable(runtime: str, purpose: str) -> None:
    if os.environ.get("MINING_PIPELINE_REQUIRE_BROWSER") == "1":
        pytest.fail(f"CI requires {runtime} for {purpose}")
    pytest.skip(f"{runtime} is needed for {purpose}")


def require_node(purpose: str) -> str:
    node = shutil.which("node")
    if node is None:
        _unavailable("Node", purpose)
    assert node is not None
    return node


def require_typescript(purpose: str) -> Path:
    """The pinned tsc launcher, run with ``node``. A missing install skips locally and fails in
    CI; an install of another version fails anywhere, since it compiles different JavaScript."""

    launcher = TYPESCRIPT / "bin" / "tsc"
    if not launcher.is_file():
        _unavailable("the TypeScript compiler (npm ci --ignore-scripts)", purpose)
    pinned = json.loads((REPOSITORY_ROOT / "package.json").read_text(encoding="utf8"))
    installed = json.loads((TYPESCRIPT / "package.json").read_text(encoding="utf8"))
    wanted = pinned["devDependencies"]["typescript"]
    assert installed["version"] == wanted, (
        f"node_modules holds TypeScript {installed['version']}, package.json pins {wanted}: "
        "run npm ci --ignore-scripts"
    )
    return launcher


def browser_executable() -> str | None:
    """The browser the tests drive: the pipeline's own choice (``view_check.find_browser``), a
    ``CHROME_BIN`` that names none failing the test."""

    from mining_pipeline.engine.publication.view_check import find_browser

    try:
        return find_browser()
    except ValueError as exc:
        pytest.fail(str(exc))


def require_browser(purpose: str) -> str:
    browser = browser_executable()
    if browser is None:
        _unavailable("Chromium", purpose)
    assert browser is not None
    return browser


def run_node(
    node: str,
    tmp_path: Path,
    script: str,
    *,
    name: str = "checks.cjs",
    timeout: float = 20,
    syntax_only: bool = False,
) -> subprocess.CompletedProcess[str]:
    """Run ``script`` (or only parse it) and fail with its output unless Node exits cleanly."""

    path = tmp_path / name
    path.write_text(script, encoding="utf8")
    result = subprocess.run(
        [node, *(["--check"] if syntax_only else []), str(path)],
        capture_output=True,
        text=True,
        timeout=timeout,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return result


def run_product_script(
    node: str, tmp_path: Path, source: str, checks: str, *, name: str = "checks.cjs"
) -> subprocess.CompletedProcess[str]:
    """Run the shipped product script ``source`` (relative to ``products/``) followed by ``checks``."""

    text = (SRC_PRODUCTS / source).read_text(encoding="utf8")
    return run_node(node, tmp_path, text + checks, name=name)


def before_first_draw(page: str, checks: str) -> str:
    assert page.count(FIRST_DRAW) == 1
    return page.replace(FIRST_DRAW, checks + FIRST_DRAW)


def browser_result(
    browser: str,
    tmp_path: Path,
    page: str,
    result_id: str,
    *,
    window: str = "900,700",
    budget_ms: int = 3000,
    timeout: float = 50,
    path: Path | None = None,
    headless: str = "--headless",
    url: str | None = None,
    flags: tuple[str, ...] = (),
) -> Any:
    """Load ``page`` in headless Chromium and return the JSON it writes to ``<pre id=result_id>``.

    The page is written to ``path`` and opened from disk, or from ``url`` where a test serves it.
    SwiftShader gives every machine the same software WebGL, so rendered pixels and picking do
    not depend on the local graphics driver. ``flags`` are further command-line switches.
    """

    path = path or tmp_path / f"{result_id}.html"
    path.write_text(page, encoding="utf8")

    def load(profile: str) -> subprocess.CompletedProcess[bytes]:
        return subprocess.run(
            [
                browser,
                headless,
                "--no-sandbox",
                "--no-first-run",
                "--disable-background-networking",
                "--enable-unsafe-swiftshader",
                "--use-angle=swiftshader",
                f"--user-data-dir={tmp_path / profile}",
                f"--window-size={window}",
                f"--virtual-time-budget={budget_ms}",
                *flags,
                "--dump-dom",
                url or path.as_uri(),
            ],
            capture_output=True,
            timeout=timeout,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )

    # Software WebGL competes for the processor with whatever else the machine runs (an
    # inversion, the other test workers), and a browser that starts slowly under that load can
    # overrun the timeout once. The page is loaded once more, in a new profile since the killed
    # browser may still hold the first one; a page that really hangs overruns again and fails.
    try:
        result = load("browser")
    except subprocess.TimeoutExpired:
        result = load("browser-again")
    assert result.returncode == 0, result.stderr.decode("utf8", errors="replace")[-2000:]
    match = re.search(
        rf'<pre id="{re.escape(result_id)}">(.*?)</pre>',
        result.stdout.decode("utf8", errors="replace"),
        re.S,
    )
    assert match, result.stderr.decode("utf8", errors="replace")[-2000:]
    return json.loads(html.unescape(match.group(1)))
