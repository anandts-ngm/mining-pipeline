"""Structural rules that hold only while a test holds them.

The repo's working pattern is three layers: ``core/`` transforms data and knows nothing about
runs, ``products/`` renders deliverables and knows nothing about runs either, and ``phases/``
orchestrate. Each rule here exists because its violation already happened once and cost a day:
phases grew their own copies of document rendering, god-modules accumulated until a 2,000-line
phase hid a never-emitted notes list, and the same raster anti-pattern was written three times
because no shared home existed for it.

Two of these are ratchets. A ratchet pins today's offenders and permits only shrinkage, because
demanding an immediate fix of five modules blocks the rule from ever landing, while permitting
one new offender quietly repeals it.
"""

from __future__ import annotations

import ast
from importlib.util import resolve_name
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src" / "mining_pipeline"


def _imports(path: Path) -> set[str]:
    names: set[str] = set()
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            package = "mining_pipeline." + ".".join(path.relative_to(SRC).parts[:-1])
            module = (
                resolve_name("." * node.level + (node.module or ""), package)
                if node.level
                else node.module or ""
            )
            names.add(module)
            names.update(module + "." + alias.name for alias in node.names)
    return names


def test_products_render_data_and_know_nothing_about_runs() -> None:
    """A product writer takes plain data and a path.

    The moment one reads a RunContext or reaches into a phase, content and rendering re-entangle
    and the writer stops being reusable by the next phase - which is the whole reason the layer
    exists.
    """

    for path in sorted((SRC / "products").rglob("*.py")):
        imported = _imports(path)
        offenders = {
            name
            for name in imported
            if name.startswith(
                ("mining_pipeline.phases", "mining_pipeline.pipeline", "mining_pipeline.engine")
            )
        }
        assert not offenders, f"{path.name} imports the orchestration layer: {sorted(offenders)}"
        # Names in code, not words in prose: the docstring explaining the rule may say
        # "RunContext"; the code must never touch one.
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        used = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)} | {
            node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)
        }
        assert "RunContext" not in used, f"{path.name} uses RunContext"


def test_raw_acquisition_readers_do_not_import_normalization_or_workflows():
    paths = [
        *SRC.glob("core/geochemistry/*_readers.py"),
        *SRC.glob("core/drilling/*_readers.py"),
        *SRC.glob("core/magnetics/*_readers.py"),
        SRC / "core/ip/iris_binary.py",
    ]
    for path in paths:
        forbidden = {
            name
            for name in _imports(path)
            if name.startswith(("mining_pipeline.engine", "mining_pipeline.products"))
            or ".normalization" in name
            or ".normalized_data" in name
        }
        assert not forbidden, f"{path}: raw parsing imports processing/storage: {forbidden}"


def test_domain_processing_does_not_depend_on_runs_or_rendering():
    """``RunContext`` lives in ``phases``, so this also keeps core free of run orchestration."""

    for path in (SRC / "core").rglob("*.py"):
        forbidden = {
            name
            for name in _imports(path)
            if name.startswith(
                ("mining_pipeline.engine", "mining_pipeline.products", "mining_pipeline.phases")
            )
        }
        assert not forbidden, f"{path}: scientific processing imports delivery: {forbidden}"


def test_no_phase_imports_another_phase() -> None:
    """Phases are siblings, not a chain: anything two phases need belongs in core."""

    offenders = {
        path.name: reached
        for path in sorted((SRC / "phases").glob("phase*.py"))
        if (
            reached := sorted(
                name
                for name in _imports(path)
                if name.startswith("mining_pipeline.phases.phase")
                and not name.startswith(f"mining_pipeline.phases.{path.stem}")
            )
        )
    }
    assert offenders == {}, f"a phase must not import another phase: {offenders}"


def test_direct_docx_rendering_in_phases_only_ever_shrinks() -> None:
    """Phases declare reports through ``products.report_docx``; they do not render by hand.

    Ratchet: the remaining two exceptions predate the products layer; Phases 01 and 03 migrated.
    Removing a name here is progress; adding one reintroduces the copy-paste this layer removed.
    Phase 06 is the template for what the migration looks like.
    """

    allowed = {"phase04_prospect_ranking.py", "phase05_drone_lidar.py"}
    offenders = {
        path.name
        for path in (SRC / "phases").glob("*.py")
        if any(name == "docx" or name.startswith("docx.") for name in _imports(path))
    }
    assert offenders <= allowed, (
        f"new direct docx rendering in phases: {sorted(offenders - allowed)}; "
        "declare the report through mining_pipeline.products.report_docx instead"
    )


def test_phase_modules_stop_growing() -> None:
    """Per-module line budgets: current size plus slack, ratcheting down as modules are split.

    A phase module is orchestration - resolve inputs, call core, call products, declare outputs.
    The existing giants are grandfathered at their current size so the budget can land at all;
    the default for any module not named here is what a phase should cost once core/ and
    products/ carry the weight.
    """

    grandfathered = {
        "phase01_data_audit.py": 1500,
        "phase02_remote_sensing.py": 1980,
        # Phase 03 grew its registered-layer ingest (2026-08-28); the ingest helpers are the
        # next candidates for core/local_evidence_intake.py.
        "phase03_geology_synthesis.py": 2450,
        # Phase 04's score surfaces render through products/prospect_maps.py;
        # the QGIS project assembly and evidence intake remain the next candidates to move.
        "phase04_prospect_ranking.py": 2560,
        "phase05_drone_lidar.py": 1300,
        "phase07_rock_chip_sampling.py": 830,
        "phase08_orientation_geochem.py": 1040,
        # Phase 09 carries its deliverable products plus a QGIS master and anomaly map; its
        # data work already lives in core/soil_grid.py. Budgets are landing sizes, to ratchet.
        "phase09_soil_grid.py": 1250,
        # Phase 10 writes the full decision package - evidence database, ranking, per-target
        # sheets, decision log, maps, report, QGIS master; scoring math lives in
        # core/target_integration.py.
        # Decision-area orchestration binds its source and effective geometry before scoring,
        # preserves the separate licence and carries that immutable domain into planning.
        # Spatial validation and shared map styling live outside the phase modules.
        "phase10_integration.py": 1640,
        # Phase 11's geometry lives in core/interpretation/followup_planning.py and its
        # magnetics-only proposal in core/interpretation/magnetic_followup.py; the module carries
        # eight deliverable folders, the execution-planning QGIS project, the hand-over of that
        # proposal and the delivered IP lines (core/ip/survey.py).
        "phase11_followup.py": 1150,
        # Phase 99 assembles, verifies and registers the package; collection and integrity
        # logic lives in engine/publication/deliverables.py.
        "phase99_deliverables.py": 1000,
    }
    default_budget = 800
    for path in sorted((SRC / "phases").glob("phase*.py")):
        lines = len(path.read_text(encoding="utf-8").splitlines())
        budget = grandfathered.get(path.name, default_budget)
        assert lines <= budget, (
            f"{path.name} is {lines} lines against a budget of {budget}. Move data work into "
            "core/, rendering into products/, and if the budget is genuinely too small, raising "
            "it is a deliberate edit here - not a side effect."
        )
