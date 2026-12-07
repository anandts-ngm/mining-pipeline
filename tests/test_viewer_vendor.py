"""vendor_three.js is three.js, three-mesh-bvh and meshoptimizer's decoder as `npm run vendor`
builds them, and holds no more and no fewer names than the viewer's TypeScript is typed against;
the meshopt WebAssembly modules Python runs are those meshoptimizer's packages carry, as
`npm run vendor` writes them."""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path

import pytest

from mining_pipeline.core.spatial import meshopt
from mining_pipeline.products.scene_browser import VENDORED_SCRIPTS, VIEWER
from tests.helpers.browser import REPOSITORY_ROOT, require_node

ENTRY = REPOSITORY_ROOT / "tools" / "vendor_three.mjs"
BUILD = REPOSITORY_ROOT / "tools" / "vendor_three_build.mjs"
VENDOR = VIEWER / "vendor_three.js"
MESHOPT_BUILD = REPOSITORY_ROOT / "tools" / "vendor_meshopt.mjs"
MESHOPT = Path(meshopt.__file__).parent


def _pinned(name: str) -> str:
    return json.loads((REPOSITORY_ROOT / "package.json").read_text(encoding="utf8"))[
        "devDependencies"
    ][name]


def _require_vendor_packages(purpose: str) -> None:
    """The pinned esbuild, three, three-mesh-bvh and meshoptimizer, which `npm ci
    --ignore-scripts` installs. A missing install skips locally and fails in CI; another version
    fails anywhere, since it builds another file."""

    for name in ("esbuild", "three", "three-mesh-bvh", "meshoptimizer"):
        installed = REPOSITORY_ROOT / "node_modules" / name / "package.json"
        if not installed.is_file():
            if os.environ.get("MINING_PIPELINE_REQUIRE_BROWSER") == "1":
                pytest.fail(f"CI requires {name} (npm ci --ignore-scripts) for {purpose}")
            pytest.skip(f"{name} (npm ci --ignore-scripts) is needed for {purpose}")
        version = json.loads(installed.read_text(encoding="utf8"))["version"]
        assert version == _pinned(name), (
            f"node_modules holds {name} {version}, package.json pins {_pinned(name)}: "
            "run npm ci --ignore-scripts"
        )


def _build(node: str, entry: Path, output: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [node, str(BUILD), str(entry), str(output)],
        capture_output=True,
        text=True,
        timeout=300,
        cwd=REPOSITORY_ROOT,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
    )


def _entry_names() -> set[str]:
    blocks = re.findall(r"export\s*\{([^}]*)\}", ENTRY.read_text(encoding="utf8"))
    return {name.strip() for block in blocks for name in block.split(",") if name.strip()}


def _declared_names() -> set[str]:
    text = (VIEWER / "vendor_three.d.ts").read_text(encoding="utf8")
    unions = re.findall(r"type Vendor\w+Names\s*=([^;]*);", text)
    return {name for union in unions for name in re.findall(r'"(\w+)"', union)}


def test_the_vendored_scripts_are_the_inlined_scripts_without_typescript() -> None:
    assert VENDORED_SCRIPTS == ("vendor_three.js",)
    assert not (VIEWER / "vendor_three.ts").exists()


def test_the_vendored_global_holds_the_names_the_viewer_is_typed_against() -> None:
    node = require_node("the vendored three.js check")
    # The built script, run as the page runs it, defines THREE with exactly the entry's names.
    script = (
        "const vm=require('vm'),fs=require('fs'),context={};vm.createContext(context);"
        "vm.runInContext(fs.readFileSync(process.argv[1],'utf8')+';globalThis.T=THREE;',context);"
        "console.log(JSON.stringify(Object.keys(context.T).sort()));"
    )
    result = subprocess.run(
        [node, "-e", script, str(VENDOR)],
        capture_output=True,
        text=True,
        timeout=120,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
    )
    assert result.returncode == 0, result.stderr
    built = set(json.loads(result.stdout))
    assert built == _entry_names() == _declared_names()


def test_the_vendored_script_names_its_versions_and_is_never_edited() -> None:
    first = VENDOR.read_text(encoding="utf8").split("\n", 1)[0]
    assert first == (
        "// vendor_three.js is generated from tools/vendor_three.mjs by `npm run vendor`: "
        f"three {_pinned('three')}, three-mesh-bvh {_pinned('three-mesh-bvh')}, "
        f"meshoptimizer {_pinned('meshoptimizer')}, bundled by esbuild {_pinned('esbuild')}. "
        "Never edit it."
    )


def test_committed_meshopt_modules_are_what_npm_run_vendor_writes(tmp_path: Path) -> None:
    """Python encodes and reads back the view's surfaces with the WebAssembly modules
    meshoptimizer's packages carry, the decoder's from the package the page's decoder is bundled
    from; each is listed in the code identity of the runs that use it."""

    node = require_node("the vendored meshopt check")
    _require_vendor_packages("the vendored meshopt check")
    result = subprocess.run(
        [node, str(MESHOPT_BUILD), str(tmp_path)],
        capture_output=True,
        text=True,
        timeout=120,
        cwd=REPOSITORY_ROOT,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert meshopt.PROVENANCE_ASSETS == ("meshopt_encoder.wasm", "meshopt_decoder.wasm")
    for name in meshopt.PROVENANCE_ASSETS:
        built = (tmp_path / name).read_bytes()
        assert built[:4] == b"\0asm", name
        assert built == (MESHOPT / name).read_bytes(), "run npm run vendor and commit the result"


def test_committed_vendored_script_is_what_npm_run_vendor_builds(tmp_path: Path) -> None:
    node = require_node("the vendored three.js check")
    _require_vendor_packages("the vendored three.js check")
    output = tmp_path / "vendor_three.js"
    result = _build(node, ENTRY, output)
    assert result.returncode == 0, result.stdout + result.stderr
    assert output.read_bytes() == VENDOR.read_bytes(), "run npm run vendor and commit the result"


def test_a_vendored_build_that_would_cut_its_page_is_refused(tmp_path: Path) -> None:
    node = require_node("the vendored three.js check")
    _require_vendor_packages("the vendored three.js check")
    # esbuild writes "</script" in a string as "<\/script", which means the same; "<!--" it
    # leaves as it is, and the build refuses it rather than rewrite code it cannot read.
    closing = tmp_path / "closing.mjs"
    closing.write_text('export const tag = "</script>";\n', encoding="utf8")
    built = tmp_path / "closing.js"
    assert _build(node, closing, built).returncode == 0
    assert "</script" not in built.read_text(encoding="utf8").casefold()
    opening = tmp_path / "opening.mjs"
    opening.write_text('export const note = "a <!-- b";\n', encoding="utf8")
    refused = _build(node, opening, tmp_path / "opening.js")
    assert refused.returncode != 0
    assert "the vendored build holds <!--" in refused.stderr
    assert not (tmp_path / "opening.js").exists()
