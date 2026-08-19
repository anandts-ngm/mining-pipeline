"""Phases 00-05 are deterministic, and nothing on their path may reach a model provider.

The pipeline does own an AI surface - ``mining_pipeline ai`` and the geospatial_ai review workflow -
so "no provider anywhere" is the wrong claim. What has to hold is narrower and more useful: running
a phase must not be able to call one. Two things are checked, because either alone is weak.

Statically, no phase module may import the live boundary. That is the rule a future edit would
break first, and it names the offending file.

At runtime, no provider SDK may be loaded after the whole registry is built. This is the claim that
actually matters, and it cannot be read off the imports: the phase path does pull in the provider
*wrapper* modules, because ``mining_pipeline.ai.fingerprint`` triggers the package ``__init__``
which re-exports them. The wrappers import their SDKs lazily inside a client factory, so the
process ends up holding no ``openai`` and no ``anthropic`` - and a client that was never
constructed cannot make a request, whatever configuration or key is present.
"""

from __future__ import annotations

import ast
import json
import subprocess
import sys
from pathlib import Path

PHASES_DIR = Path(__file__).resolve().parents[1] / "src" / "mining_pipeline" / "phases"

#: The live boundary, and the third-party clients behind it. Importing any of these from a phase
#: would put a network call one function call away from deterministic processing.
FORBIDDEN_PREFIXES = (
    "mining_pipeline.ai.providers",
    "mining_pipeline.ai.catalog",
    "mining_pipeline.geospatial_ai.ai_first",
    "mining_pipeline.geospatial_ai.execution",
    "mining_pipeline.geospatial_ai.responses",
    "openai",
    "anthropic",
)


def _imported_modules(path: Path) -> set[str]:
    """Every module name the file imports, including inside functions."""

    names: set[str] = set()
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            names.add(node.module)
            names.update(f"{node.module}.{alias.name}" for alias in node.names)
    return names


def test_no_phase_module_imports_the_live_provider_boundary() -> None:
    offenders: list[str] = []
    for path in sorted(PHASES_DIR.glob("*.py")):
        for name in sorted(_imported_modules(path)):
            if name.startswith(FORBIDDEN_PREFIXES):
                offenders.append(f"{path.name} imports {name}")
    assert not offenders, (
        "phases must stay deterministic; move the shared piece into a provider-free module "
        f"instead: {offenders}"
    )


def test_building_every_phase_loads_no_provider_sdk() -> None:
    """The claim the static check cannot make, in a clean interpreter.

    A subprocess is the point: this suite imports the AI surface elsewhere, so asserting against
    the current process would pass or fail on test ordering rather than on the phase path.
    """

    probe = (
        "import json, sys\n"
        "from mining_pipeline.pipeline import PHASE_CLASSES, load_project\n"
        "load_project('config/areas/buduunkhad.yaml')\n"
        "for cls in PHASE_CLASSES:\n"
        "    cls()\n"
        "sdks = sorted(m for m in sys.modules if m.split('.')[0] in {'openai', 'anthropic'})\n"
        # A JSON last line survives whatever the imports print on the way past.
        "print(json.dumps({'phases': len(PHASE_CLASSES), 'sdks': sdks}))\n"
    )
    completed = subprocess.run(  # noqa: S603 - fixed argv, no shell
        [sys.executable, "-c", probe],
        capture_output=True,
        text=True,
        cwd=Path(__file__).resolve().parents[1],
        timeout=300,
    )
    assert completed.returncode == 0, completed.stderr
    result = json.loads(completed.stdout.strip().splitlines()[-1])
    assert result["phases"] >= 6, "expected the full phase registry to be constructed"
    assert not result["sdks"], (
        f"a provider SDK was imported while building the phases: {result['sdks']}"
    )
