"""The 3-D viewer's TypeScript is its source; the committed JavaScript is what tsc makes of it."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from mining_pipeline.core.datasets.code_identity import asset_path, static_dependency_records
from mining_pipeline.engine.workflows import drill_logs
from mining_pipeline.products import scene_browser
from mining_pipeline.products.scene_browser import (
    CREDITS,
    EARLY_SCRIPTS,
    VENDORED_SCRIPTS,
    VIEWER,
    VIEWER_SCRIPTS,
)
from tests.helpers.browser import REPOSITORY_ROOT, require_node, require_typescript

SRC = REPOSITORY_ROOT / "src" / "mining_pipeline"
#: Every script a page inlines: those before its data and those after.
INLINED = (*EARLY_SCRIPTS, *VIEWER_SCRIPTS)


def test_the_code_identity_of_a_scene_run_binds_every_inlined_script() -> None:
    # PROVENANCE_ASSETS is a literal the identity scan reads from source, so it repeats the files
    # EARLY_SCRIPTS, VIEWER_SCRIPTS and CREDITS order; they must not drift apart.
    assert sorted(scene_browser.PROVENANCE_ASSETS) == sorted(
        f"viewer/{name}" for name in (*INLINED, *CREDITS)
    )
    owner = Path(drill_logs.__file__)
    assert {asset_path(owner, asset) for asset in drill_logs.PROVENANCE_ASSETS} <= {
        asset_path(Path(scene_browser.__file__), asset) for asset in scene_browser.PROVENANCE_ASSETS
    }
    bound = {
        record.path
        for record in static_dependency_records(
            ("mining_pipeline.engine.workflows.adapters.interpretation_scene",)
        )
    }
    assert {f"mining_pipeline/products/viewer/{name}" for name in (*INLINED, *CREDITS)} <= bound


@pytest.mark.parametrize("marker", ["</script>", "</SCRIPT ", "<!--"])
@pytest.mark.parametrize("cut", ["scene_loading.js", "scene_tools.js", "vendor_three.js"])
def test_a_viewer_script_that_would_cut_its_page_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, marker: str, cut: str
) -> None:
    # Whether it runs before the page's data or after it.
    for name in (*INLINED, *CREDITS):
        shutil.copyfile(VIEWER / name, tmp_path / name)
    assert "<script" in scene_browser.render_scene_html({})
    with (tmp_path / cut).open("a", encoding="utf-8") as script:
        script.write(f"const note = '{marker}';\n")
    monkeypatch.setattr(scene_browser, "VIEWER", tmp_path)

    with pytest.raises(ValueError, match=f"viewer/{cut} holds .* which would cut the page"):
        scene_browser.render_scene_html({})


def _header(script: Path) -> str:
    return (
        f"// {script.name} is generated from {script.stem}.ts by `npm run build`: "
        "edit the TypeScript, never the JavaScript.\n"
    )


def _compiled() -> list[Path]:
    """The viewer's scripts tsc writes: every .js but the vendored ones (test_viewer_vendor)."""

    return [path for path in VIEWER.glob("*.js") if path.name not in VENDORED_SCRIPTS]


def test_every_viewer_script_is_compiled_from_typescript_and_inlined() -> None:
    sources = {path.stem for path in VIEWER.glob("*.ts") if not path.name.endswith(".d.ts")}
    compiled = {path.stem for path in _compiled()}
    assert sources == compiled, (
        "each viewer .ts has its compiled .js beside it, and no .js lacks one"
    )
    assert all((VIEWER / name).is_file() for name in VENDORED_SCRIPTS)
    # The page inlines every compiled and vendored script, once, and nothing else; a script left
    # out of the order would be shipped but never run.
    assert sorted(INLINED) == sorted([*(f"{stem}.js" for stem in compiled), *VENDORED_SCRIPTS])
    stray = sorted(
        path.relative_to(SRC).as_posix() for path in SRC.rglob("*.js") if path.parent != VIEWER
    )
    assert not stray, f"hand-written JavaScript outside the compiled viewer: {stray}"
    for name in (name for name in INLINED if name not in VENDORED_SCRIPTS):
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
    committed = {path.name: path.read_bytes() for path in _compiled()}
    assert built.keys() == committed.keys()
    stale = sorted(name for name in built if built[name] != committed[name])
    assert not stale, f"run npm run build and commit the result; stale: {stale}"
