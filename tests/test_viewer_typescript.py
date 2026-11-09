"""The 3-D viewer's TypeScript is its source; the committed JavaScript is what tsc makes of it."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

from mining_pipeline.products.scene_browser import VIEWER, VIEWER_SCRIPTS
from tests.helpers.browser import REPOSITORY_ROOT, require_node, require_typescript

SRC = REPOSITORY_ROOT / "src" / "mining_pipeline"


def _header(script: Path) -> str:
    return (
        f"// {script.name} is generated from {script.stem}.ts by `npm run build`: "
        "edit the TypeScript, never the JavaScript.\n"
    )


def test_every_viewer_script_is_compiled_from_typescript_and_inlined() -> None:
    sources = {path.stem for path in VIEWER.glob("*.ts") if not path.name.endswith(".d.ts")}
    compiled = {path.stem for path in VIEWER.glob("*.js")}
    assert sources == compiled, (
        "each viewer .ts has its compiled .js beside it, and no .js lacks one"
    )
    # The page inlines every compiled script and nothing else; a script left out of the order
    # would be shipped but never run.
    assert sorted(VIEWER_SCRIPTS) == sorted(f"{stem}.js" for stem in compiled)
    stray = sorted(
        path.relative_to(SRC).as_posix() for path in SRC.rglob("*.js") if path.parent != VIEWER
    )
    assert not stray, f"hand-written JavaScript outside the compiled viewer: {stray}"
    for name in VIEWER_SCRIPTS:
        script = VIEWER / name
        text = script.read_text(encoding="utf8")
        assert text.startswith(_header(script)), f"{name} lacks its generated-file header"
        # A module would need a loader; the page inlines classic scripts sharing one scope.
        assert not any(line.startswith(("import ", "export ")) for line in text.splitlines()), (
            f"{name} compiled to a module"
        )


def test_committed_viewer_javascript_is_what_tsc_compiles(tmp_path: Path) -> None:
    node = require_node("the viewer's compiled JavaScript check")
    tsc = require_typescript("the viewer's compiled JavaScript check")
    result = subprocess.run(
        [node, str(tsc), "-p", str(REPOSITORY_ROOT / "tsconfig.json"), "--outDir", str(tmp_path)],
        capture_output=True,
        text=True,
        timeout=120,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    built = {path.name: path.read_bytes() for path in tmp_path.glob("*.js")}
    committed = {path.name: path.read_bytes() for path in VIEWER.glob("*.js")}
    assert built.keys() == committed.keys()
    stale = sorted(name for name in built if built[name] != committed[name])
    assert not stale, f"run npm run build and commit the result; stale: {stale}"
