"""The boundary between ``core`` and ``phases``, enforced rather than documented.

The rule is one sentence: **core is RunContext-free**. Anything that needs a run — its context,
register, provenance or gate decisions — belongs in ``phases``. Anything testable by handing it
paths and values belongs in ``core``.

The rule held for a long time by convention alone, which is exactly how such rules rot: one
import of ``RunContext`` into a core module, and the layering is gone with nothing to notice.
These tests are cheap and they fail loudly.
"""

from __future__ import annotations

import ast
from pathlib import Path

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
CORE = REPOSITORY_ROOT / "src" / "mining_pipeline" / "core"
PHASES = REPOSITORY_ROOT / "src" / "mining_pipeline" / "phases"


def _modules(directory: Path) -> list[Path]:
    return sorted(path for path in directory.glob("*.py") if path.name != "__init__.py")


def _imported_modules(path: Path) -> set[str]:
    """Every module named by an import in ``path``, dotted and fully qualified where possible."""

    tree = ast.parse(path.read_text(encoding="utf8"), filename=str(path))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            names.add(node.module)
            names.update(f"{node.module}.{alias.name}" for alias in node.names)
    return names


def test_core_never_imports_a_phase() -> None:
    """Dependencies point one way. A core module that reaches into ``phases`` inverts the layers
    and makes the capability untestable without standing up a run."""

    offenders = {
        path.name: sorted(
            name for name in _imported_modules(path) if "mining_pipeline.phases" in name
        )
        for path in _modules(CORE)
    }
    offenders = {name: imports for name, imports in offenders.items() if imports}
    assert offenders == {}, (
        f"core must not import phases; move the shared piece down into core instead: {offenders}"
    )


def test_core_is_runcontext_free() -> None:
    """The load-bearing half of the rule.

    ``RunContext`` is the marker for orchestration: a function that takes one is sequencing a
    run, not computing a result. Naming it in ``core`` is how a phase's logic quietly migrates
    into the shared layer, taking its phase-specific assumptions with it.

    Only the types ``phases/base.py`` defines count. ``QAQCReport`` deliberately does not: it is
    declared in ``core/qaqc.py`` and is an ordinary value — a report a capability can produce
    without knowing anything about the run that asked for it.
    """

    run_types = ("RunContext", "PhaseResult")
    offenders: dict[str, list[str]] = {}
    for path in _modules(CORE):
        text = path.read_text(encoding="utf8")
        found = sorted(name for name in run_types if name in text)
        if found:
            offenders[path.name] = found
    assert offenders == {}, (
        "core must not reference run-orchestration types; a function needing a RunContext "
        f"belongs in phases/: {offenders}"
    )


def test_no_phase_imports_another_phase() -> None:
    """Phases are siblings, not a chain.

    A phase reaching into another phase couples two orchestrations and hides shared domain data
    inside whichever phase happened to define it first. Anything two phases need is, by
    definition, core.
    """

    offenders: dict[str, list[str]] = {}
    for path in _modules(PHASES):
        if path.name == "base.py":
            continue
        reached = sorted(
            name
            for name in _imported_modules(path)
            if "mining_pipeline.phases.phase" in name and path.stem not in name
        )
        if reached:
            offenders[path.name] = reached
    assert offenders == {}, (
        "a phase must not import another phase; shared constants and logic belong in core: "
        f"{offenders}"
    )


def test_core_modules_are_named_for_capabilities_not_phases() -> None:
    """A core module named after a phase reads as that phase's private code, which is the
    confusion this layout exists to prevent — and it hides reuse: the drone survey reader and the
    QGIS writer both serve more than the phase that first needed them."""

    phase_named = [path.name for path in _modules(CORE) if path.stem.startswith("phase")]
    assert phase_named == [], (
        "name core modules for what they do, not for the phase that first needed them: "
        f"{phase_named}"
    )
