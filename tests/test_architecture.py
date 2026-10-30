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


def _package(path: Path) -> str:
    """The package a module's relative imports resolve against."""

    return ".".join(("mining_pipeline", *path.relative_to(SRC).parts[:-1]))


def _imports(path: Path) -> set[str]:
    names: set[str] = set()
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            module = (
                resolve_name("." * node.level + (node.module or ""), _package(path))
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
        *SRC.glob("core/radiometrics/*_readers.py"),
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


def test_phase_modules_stop_growing() -> None:
    """Per-module line budgets: current size plus slack, ratcheting down as modules are split.

    A phase module is orchestration - resolve inputs, call core, call products, declare outputs.
    The existing giants are grandfathered at their current size so the budget can land at all;
    the default for any module not named here is what a phase should cost once core/ and
    products/ carry the weight.
    """

    grandfathered = {
        "phase01_data_audit.py": 1350,
        # Phase 03's registered-layer ingest helpers are the next candidates to move into core/.
        "phase03_geology_synthesis.py": 1750,
        "phase08_orientation_geochem.py": 900,
        # Phase 09 carries its deliverable products plus a QGIS master and anomaly map; its
        # data work already lives in core/soil_grid.py.
        "phase09_soil_grid.py": 950,
    }
    sizes = {
        path.name: len(path.read_text(encoding="utf-8").splitlines())
        for path in sorted((SRC / "phases").glob("phase*.py"))
    }
    _hold_budgets(sizes, grandfathered, default=800, margin=100, kind="phase module")


#: Modules outside ``phases/`` over the 1,500-line default, pinned near their size when the
#: ratchet landed on 30 October 2026. They may only shrink: split one, then lower or remove its
#: entry here.
LARGE_MODULES = {
    "core/drilling/package_scene.py": 1850,
    "core/geology/geological_model.py": 2650,
    "core/interpretation/target_geometry.py": 1550,
    "engine/workflows/drill_targeting.py": 1750,
    "engine/workflows/magnetics.py": 2250,
    "products/drill_package.py": 1850,
    "products/drill_package_sections.py": 1600,
    "products/inversion_figures.py": 2200,
    "products/magnetics.py": 1850,
    "products/qgis_project.py": 2000,
}

#: Functions and methods over the 300-line default, pinned the same way.
LONG_FUNCTIONS = {
    "core/drilling/package_scene.py::design_expectations": 375,
    "core/geology/geological_model.py::build_geological_model": 700,
    "core/ip/inversion_3d.py::_invert_lines_3d": 350,
    "core/magnetics/bodies.py::write_scope_bodies": 375,
    "core/magnetics/ground.py::process_ground_campaign": 350,
    "core/magnetics/numerical_inversion.py::run_inversions": 525,
    "core/remote_sensing/aster_spectral.py::process_scene": 700,
    "core/remote_sensing/thermal.py::process_scene": 400,
    "engine/workflows/magnetics.py::process_campaign": 900,
    "engine/workflows/magnetics.py::_process_ground_only_campaign": 400,
    "engine/workflows/radiometrics.py::process_campaign": 325,
    "pipeline.py::run_pipeline": 525,
    "products/ip.py::_write_delivery": 325,
    "products/qgis_project.py::write_layered_qgz": 400,
    "products/satellite.py::write_project": 325,
}

#: Import cycles that existed when the cycle rule landed, each with what ties it. Each goes
#: through an import inside a function; untangle one, then remove it here.
KNOWN_CYCLES = {
    frozenset({"core.datasets.normalized_data", "core.datasets.scientific_contract"}): (
        "NormalizedData.scientific_contract is a shortcut to contract_from_normalized"
    ),
    frozenset({"core.geochemistry.assay_lab", "core.geochemistry.soil_grid"}): (
        "assay_lab splits repeat jobs with soil_grid's splitter"
    ),
    frozenset({"engine.storage.run_manifest", "engine.storage.run_storage"}): (
        "run_storage loads the manifest of a run it resolves"
    ),
    frozenset({"core.magnetics.measurements", "core.magnetics.processing"}): (
        "measurements borrows processing's private observation frame and raster sampler"
    ),
    frozenset({"core.magnetics.acquisition", "core.magnetics.points"}): (
        "points borrows acquisition's hashing and field-column helpers"
    ),
    frozenset({"core.magnetics.numerical_inversion", "core.magnetics.response_validation"}): (
        "response_validation borrows numerical_inversion's private _off_node_planes"
    ),
    frozenset({"core.ip.ensemble", "core.ip.inversion"}): (
        "the ensemble re-solves through inversion, which hands its ensembles back to it"
    ),
    frozenset(
        {"core.ip.inversion_2d", "core.ip.model_support", "core.ip.survey", "core.ip.workflow"}
    ): (
        "model_support places stations through survey, which loads a finished inversion through "
        "workflow"
    ),
}


def _modules() -> dict[str, Path]:
    return {
        path.relative_to(SRC).as_posix(): path
        for path in sorted(SRC.rglob("*.py"))
        if "__pycache__" not in path.parts
    }


def _hold_budgets(
    sizes: dict[str, int], budgets: dict[str, int], *, default: int, margin: int, kind: str
) -> None:
    """Each size within its budget, and each budget no looser than it must be.

    A pinned entry is stale once its code is gone, back under the default, or more than
    ``margin`` lines below its budget: a split module could otherwise grow back to its old size.
    """

    over = {
        name: (lines, budgets.get(name, default))
        for name, lines in sizes.items()
        if lines > budgets.get(name, default)
    }
    assert not over, (
        f"{kind}s over their line budget (lines, budget): {over}. Split it; raising a budget is "
        "a deliberate edit here, not a side effect."
    )
    gone = sorted(set(budgets) - set(sizes))
    assert not gone, f"budgets for {kind}s that no longer exist: {gone}"
    loose = {
        name: (sizes[name], budget)
        for name, budget in budgets.items()
        if name in sizes and (sizes[name] <= default or budget - sizes[name] > margin)
    }
    assert not loose, (
        f"{kind} budgets looser than their code (lines, budget): {loose}. Lower each to near "
        f"its size, or remove it once the code is within the default of {default}."
    )


def test_modules_stop_growing() -> None:
    """The phase budget's rule for every other module: past 1,500 lines a module stops growing.

    The giants moved out of the phases into workflows and products, where no budget held them.
    """

    sizes = {
        name: len(path.read_text(encoding="utf-8").splitlines())
        for name, path in _modules().items()
        if not name.startswith("phases/")
    }
    _hold_budgets(sizes, LARGE_MODULES, default=1500, margin=100, kind="module")


def _function_lengths(name: str, tree: ast.Module) -> dict[str, int]:
    """Every function and method by qualified name, also under module-level ``if``, ``try`` or
    ``with`` and in nested classes; a function's own nested functions count as its lines. A
    property's getter and setter share a name, so the longer one stands for both."""

    lengths: dict[str, int] = {}

    def visit(nodes: list, prefix: str) -> None:
        for node in nodes:
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                key = f"{name}::{prefix}{node.name}"
                length = (node.end_lineno or node.lineno) - node.lineno + 1
                lengths[key] = max(lengths.get(key, 0), length)
            elif isinstance(node, ast.ClassDef):
                visit(node.body, f"{prefix}{node.name}.")
            else:
                for field in ("body", "orelse", "finalbody", "handlers", "cases"):
                    children = getattr(node, field, None)
                    if isinstance(children, list):
                        visit(children, prefix)

    visit(tree.body, "")
    return lengths


def test_functions_stop_growing() -> None:
    lengths: dict[str, int] = {}
    for name, path in _modules().items():
        lengths.update(
            _function_lengths(name, ast.parse(path.read_text(encoding="utf-8"), filename=str(path)))
        )
    _hold_budgets(lengths, LONG_FUNCTIONS, default=300, margin=50, kind="function")


def _runtime_imports(path: Path, modules: set[str]) -> set[str]:
    """The package modules ``path`` imports when it runs, inside functions too.

    Imports under ``if TYPE_CHECKING:`` never run, so they are left out. ``from package import
    name`` reaches the submodule ``name`` when there is one, else the package itself, and every
    import reaches the packages above the module it names.
    """

    package = _package(path)
    found: set[str] = set()

    def visit(node: ast.AST) -> None:
        if isinstance(node, ast.If):
            test = node.test
            if (isinstance(test, ast.Name) and test.id == "TYPE_CHECKING") or (
                isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING"
            ):
                for child in node.orelse:
                    visit(child)
                return
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names if alias.name in modules)
        elif isinstance(node, ast.ImportFrom):
            base = (
                resolve_name("." * node.level + (node.module or ""), package)
                if node.level
                else node.module or ""
            )
            for alias in node.names:
                child = f"{base}.{alias.name}"
                if child in modules:
                    found.add(child)
                elif base in modules:
                    found.add(base)
        for child in ast.iter_child_nodes(node):
            visit(child)

    visit(ast.parse(path.read_text(encoding="utf-8"), filename=str(path)))
    # Importing a.b.c runs a/__init__.py and a/b/__init__.py first, unless the importing module
    # lies inside them: importing it already ran them.
    own = {".".join(package.split(".")[:end]) for end in range(2, package.count(".") + 2)}
    parents = {
        ".".join(module.split(".")[:end])
        for module in found
        for end in range(2, module.count(".") + 1)
    }
    return found | ((parents - own) & modules)


def test_no_new_import_cycles() -> None:
    """Two modules that import each other, even inside functions, are one module in two files:
    neither can be understood, tested or moved alone. New cycles are refused; the known ones
    may only be untangled."""

    paths = {}
    for name, path in _modules().items():
        dotted = "mining_pipeline." + name.removesuffix(".py").replace("/", ".")
        paths[dotted.removesuffix(".__init__")] = path
    graph = {
        module: _runtime_imports(path, set(paths)) - {module} for module, path in paths.items()
    }
    index: dict[str, int] = {}
    low: dict[str, int] = {}
    stack: list[str] = []
    on_stack: set[str] = set()
    cycles: set[frozenset[str]] = set()

    def connect(module: str) -> None:
        index[module] = low[module] = len(index)
        stack.append(module)
        on_stack.add(module)
        for target in graph[module]:
            if target not in index:
                connect(target)
                low[module] = min(low[module], low[target])
            elif target in on_stack:
                low[module] = min(low[module], index[target])
        if low[module] == index[module]:
            component = set()
            while True:
                member = stack.pop()
                on_stack.discard(member)
                component.add(member.removeprefix("mining_pipeline."))
                if member == module:
                    break
            if len(component) > 1:
                cycles.add(frozenset(component))

    for module in sorted(graph):
        if module not in index:
            connect(module)
    new = sorted(sorted(cycle) for cycle in cycles - set(KNOWN_CYCLES))
    assert not new, f"new import cycles: {new}"
    untangled = sorted(sorted(cycle) for cycle in set(KNOWN_CYCLES) - cycles)
    assert not untangled, f"cycles no longer present; remove them from KNOWN_CYCLES: {untangled}"
