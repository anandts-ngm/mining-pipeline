"""Every methodology file an operation reads is bound to its run, so a change to it changes the
run's identity."""

from __future__ import annotations

import ast
import json
import shutil
from pathlib import Path

import pytest

from mining_pipeline.core import methodology
from mining_pipeline.core.methodology import (
    CONTRACT_FILES,
    MethodologyReads,
    UnboundMethodologyError,
    methodology_resource_bytes,
    methodology_resource_path,
    noting_reads,
)
from mining_pipeline.engine.phase_registry import scientific_operations
from mining_pipeline.pipeline import run_pipeline
from mining_pipeline.products import glossary
from mining_pipeline.products.model_names import PAGE_METHODOLOGY
from tests.helpers.runs import LITERAL_WORKFLOW, register_literal_operation
from tests.test_architecture import runtime_import_graph

CATALOGUE = "deposit_models.json"


def _reads_the_catalogue(operation, ctx, output):
    output.mkdir(parents=True, exist_ok=True)
    (output / "catalogue.json").write_bytes(methodology_resource_bytes(CATALOGUE))


def _run(project, monkeypatch, **declarations):
    config, register, work = project
    register_literal_operation(monkeypatch, run=_reads_the_catalogue, **declarations)
    spec = work / "reads-methodology.json"
    spec.write_text(json.dumps({"inputs": {}}), encoding="utf-8")
    return run_pipeline(config, register, workflow=LITERAL_WORKFLOW, spec=spec)


def test_an_operation_reading_a_methodology_file_its_run_does_not_bind_is_refused(
    project, monkeypatch
):
    refused = _run(project, monkeypatch)

    assert f"test.literal reads the methodology file(s) {CATALOGUE}, which its run" in " ".join(
        refused.error.split()
    )
    assert not refused.phases or refused.phases[0].status != "ok"


def test_a_declared_methodology_file_is_bound_and_its_change_changes_the_run_identity(
    project, monkeypatch, tmp_path
):
    copy = tmp_path / "methodology"
    copy.mkdir()
    shutil.copy(methodology_resource_path(CATALOGUE), copy / CATALOGUE)
    resolve = methodology._resource_path
    monkeypatch.setattr(
        methodology,
        "_resource_path",
        lambda name: copy / name if name == CATALOGUE else resolve(name),
    )

    first = _run(project, monkeypatch, methodology=(CATALOGUE,))
    (copy / CATALOGUE).write_bytes((copy / CATALOGUE).read_bytes() + b"\n")
    second = _run(project, monkeypatch, methodology=(CATALOGUE,))

    assert not first.error and not second.error
    config = project[0]
    sealed = config.runs_root / second.run_id / "phases" / "02" / "scientific" / "catalogue.json"
    assert sealed.read_bytes() == (copy / CATALOGUE).read_bytes()
    bound = [
        entry for entry in first.input_snapshots[0].entries if entry.source_keys == ("methodology",)
    ]
    assert [entry.configured_path for entry in bound] == [str(copy / CATALOGUE)]
    identities = [run.execution_identity for run in (first, second)]
    assert identities[0]["phase_inputs_sha256"] != identities[1]["phase_inputs_sha256"]
    assert (
        identities[0]["methodology_contract_sha256"] == identities[1]["methodology_contract_sha256"]
    )


def test_reads_are_checked_once_the_run_knows_what_it_binds():
    reads = MethodologyReads("an operation")
    reads.note("terrain_profiles.json")
    with pytest.raises(UnboundMethodologyError, match="terrain_profiles.json"):
        reads.bind({CATALOGUE})

    reads = MethodologyReads("an operation")
    reads.bind({CATALOGUE})
    for name in (CATALOGUE, *CONTRACT_FILES):
        reads.note(name)
    with pytest.raises(UnboundMethodologyError, match="element_scales.json"):
        reads.note("element_scales.json")


def test_every_run_drawing_the_cached_glossary_binds_the_methodology_it_was_read_with():
    # The glossary is read once in a process; a run after the first must still bind the
    # catalogue its pages name the models from, or a change to it would leave that run's
    # identity unchanged (the 3-D view and the deposit maps of 16 December 2026 read it so).
    glossary.load()
    reads = MethodologyReads("a page")
    with noting_reads(reads):
        glossary.load()
    assert reads.read == set(PAGE_METHODOLOGY)

    unbound = MethodologyReads("a page")
    unbound.bind(set())
    with noting_reads(unbound), pytest.raises(UnboundMethodologyError, match=CATALOGUE):
        glossary.load()


#: The operations that draw pages, a package's sheets or a 3-D page, which carry the glossary.
PAGE_OPERATIONS = frozenset(
    {
        "drilling.database-package",
        "drilling.model-check",
        "drilling.package",
        "drilling.trench-package",
        "geochemistry.package",
        "geology.package",
        "interpretation.deposit-maps",
        "interpretation.hypothesis-evidence",
        "interpretation.mineral-systems-package",
        "interpretation.scene",
        "ip.package",
        "ip.volume-package",
        "magnetics.package",
        "remote-sensing.package",
    }
)
#: Operations whose code reaches a module that draws pages but which draw none themselves.
DRAW_NO_PAGES = {
    "magnetics.process": "takes the IP package's section helpers and the scene's assets, not pages",
    "ip.process": "takes the IP package's section helpers and the scene's assets, not pages",
    "drilling.database": "takes the scene's assets for its records, not a page",
}
WRITERS = frozenset({"write_sheets", "write_document", "render_scene_html"})
SHARED_WRITERS = frozenset(
    {"products.sheet_package", "products.scene_browser", "products.package_outputs"}
)


def _page_modules() -> set[str]:
    """The modules that call a page writer (``sheet_package.write_sheets`` or ``write_document``,
    or ``scene_browser.render_scene_html``), the shared writers themselves left out."""

    root = Path(methodology.__file__).parents[1]
    found = set()
    for path in root.rglob("*.py"):
        module = ".".join(path.relative_to(root).with_suffix("").parts)
        if module in SHARED_WRITERS:
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            called = getattr(node, "func", None) if isinstance(node, ast.Call) else None
            name = getattr(called, "attr", None) or getattr(called, "id", None)
            if name in WRITERS:
                found.add(f"mining_pipeline.{module}")
    return found


def test_every_operation_that_draws_pages_binds_the_methodology_its_glossary_is_read_with():
    # An operation's own test may draw no page through the runner, so the binding is checked
    # here for every operation; one that reaches a page-drawing module must say which it is.
    pages = _page_modules()
    graph = runtime_import_graph()

    def reached_from(module: str) -> set[str]:
        seen, todo = {module}, [module]
        while todo:
            for found in graph.get(todo.pop(), ()):
                if found not in seen:
                    seen.add(found)
                    todo.append(found)
        return seen

    for operation in scientific_operations():
        if operation.id in PAGE_OPERATIONS:
            assert set(PAGE_METHODOLOGY) <= set(operation.methodology), operation.id
            continue
        reached = pages & reached_from(operation.module)
        assert bool(reached) == (operation.id in DRAW_NO_PAGES), (
            f"{operation.id} reaches {sorted(reached)}: list it in PAGE_OPERATIONS if it draws "
            "pages, else in DRAW_NO_PAGES with why (and take out an entry that no longer reaches one)"
        )
    assert set(DRAW_NO_PAGES) <= {operation.id for operation in scientific_operations()}


def test_reads_outside_an_operation_are_not_checked():
    assert methodology_resource_bytes(CATALOGUE)


def test_declared_methodology_files_exist_and_a_catalogue_comes_with_its_library():
    # The deposit catalogue names the mineral-systems library it is read with, and reads it by
    # path, not through methodology_resource_bytes, so no read check would see a missing one.
    library = json.loads(methodology_resource_bytes(CATALOGUE))["mineral_systems"]
    for operation in scientific_operations():
        for name in operation.methodology:
            assert methodology_resource_path(name).is_file(), (operation.id, name)
        assert not CONTRACT_FILES & set(operation.methodology), operation.id
        if CATALOGUE in operation.methodology:
            assert library in operation.methodology, operation.id
