"""Execute product JavaScript in Node or a headless Chromium browser.

CI sets ``MINING_PIPELINE_REQUIRE_BROWSER=1`` so a missing runtime fails the test there instead of
skipping it; locally the test is skipped.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from mining_pipeline.engine.publication.view_frames import FIRST_DRAW

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
SRC_PRODUCTS = REPOSITORY_ROOT / "src" / "mining_pipeline" / "products"
#: The compiler ``npm ci --ignore-scripts`` installs at the version package.json pins.
TYPESCRIPT = REPOSITORY_ROOT / "node_modules" / "typescript"
#: Run first in a 3-D view page, so it opens as for a reader who has closed its guide on a first
#: open (``SceneGuide.KEY``): every test profile is new, and the guide would otherwise stand over
#: the scene's top right, where labels and the pointer's card give way to it.
GUIDE_SEEN = (
    "<script>try{localStorage.setItem('mining-pipeline.scene.guide','seen')}catch{}</script>"
)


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
    """The browser the tests drive: the pipeline's own choice (``headless.find_browser``), a
    ``CHROME_BIN`` that names none failing the test."""

    from mining_pipeline.engine.publication.headless import find_browser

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
    """Run ``script`` (or only parse it) and fail with its output unless Node exits cleanly.

    Node writes UTF-8 whatever the console's code page, so its output is read as UTF-8: read in
    the locale's encoding (cp1252 on Windows), a Mongolian word in it would leave the output
    unread and hide Node's own error behind a TypeError."""

    path = tmp_path / name
    path.write_text(script, encoding="utf8")
    result = subprocess.run(
        [node, *(["--check"] if syntax_only else []), str(path)],
        capture_output=True,
        encoding="utf8",
        errors="replace",
        timeout=timeout,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return result


def viewer_scripts(*names: str, language: str | None = "en") -> str:
    """The viewer scripts ``names`` (in ``products/viewer``) as one script, after the dictionary
    every page runs first (scene_i18n.js), which the others read the page's words from, and the
    glossary (scene_glossary.js) given the glossary every page carries (``glossary.payload``),
    which the others read the deposit models' Mongolian names and the bands' bounds from. The
    dictionary is set to ``language``, since a reader who has never chosen reads Mongolian; None
    leaves it as a new reader's."""

    from mining_pipeline.products.glossary import payload

    viewer = SRC_PRODUCTS / "viewer"
    first = ("scene_i18n.js", "scene_glossary.js")
    ordered = [*first, *(name for name in names if name not in first)]
    scripts = [(viewer / name).read_text(encoding="utf8") for name in ordered]
    glossary = json.dumps(payload(), ensure_ascii=False)
    scripts.insert(2, f"\nSceneGlossary.configure({glossary});\n")
    if language is not None:
        scripts.insert(1, f"\nSceneI18n.set({json.dumps(language)});\n")
    return "".join(scripts)


def run_product_script(
    node: str, tmp_path: Path, source: str, checks: str, *, name: str = "checks.cjs"
) -> subprocess.CompletedProcess[str]:
    """Run the shipped product script ``source`` (relative to ``products/``) followed by
    ``checks``; a viewer script after the dictionary every page runs first (:func:`viewer_scripts`)."""

    if source.startswith("viewer/"):
        text = viewer_scripts(source.removeprefix("viewer/"))
    else:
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
    url: str | None = None,
    flags: tuple[str, ...] = (),
    language: str | None = "en",
    guide: bool = False,
) -> Any:
    """Load ``page`` in headless Chromium and return the JSON it writes to ``<pre id=result_id>``.

    The page is written to ``path`` and opened from disk, or from ``url`` where a test serves it,
    by the pipeline's own harness (``engine/publication/headless``). SwiftShader gives every
    machine the same software WebGL, so rendered pixels and picking do not depend on the local
    graphics driver. ``flags`` are further command-line switches.

    A 3-D view opens in Mongolian for a reader who has never chosen, so the page is asked for
    ``language`` by its link's language parameter (``l``, read once the view has opened); None
    opens it as a new reader would. A 3-D view opens as for a reader who has closed its guide
    (``GUIDE_SEEN``); ``guide`` opens it as on a first open, the guide shown.
    """

    from mining_pipeline.engine.publication.headless import dumped, launch

    path = path or tmp_path / f"{result_id}.html"
    if not guide and 'id="guide"' in page:
        page = page.replace("<head>", "<head>" + GUIDE_SEEN, 1)
    path.write_text(page, encoding="utf8")
    width, height = (int(side) for side in window.split(","))
    address = url or path.as_uri()
    if language is not None:
        address += f"&l={language}" if "#v=" in address else f"#v=1&l={language}"

    def load(profile: str) -> subprocess.CompletedProcess[bytes]:
        return launch(
            browser, address, profile=tmp_path / profile, window=(width, height),
            budget_ms=budget_ms, timeout=timeout, extra=(*flags, "--dump-dom"),
        )  # fmt: skip

    # Software WebGL competes for the processor with whatever else the machine runs (an
    # inversion, the other test workers), and a browser that starts slowly under that load can
    # overrun the timeout once. The page is loaded once more, in a new profile since the killed
    # browser may still hold the first one; a page that really hangs overruns again and fails.
    try:
        result = load("browser")
    except subprocess.TimeoutExpired:
        result = load("browser-again")
    assert result.returncode == 0, result.stderr.decode("utf8", errors="replace")[-2000:]
    found = dumped(result, result_id)
    assert found is not None, result.stderr.decode("utf8", errors="replace")[-2000:]
    return found
