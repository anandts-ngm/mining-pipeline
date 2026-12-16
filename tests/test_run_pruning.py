"""Pruning keeps every run something wanted reads and deletes only superseded run folders.

It fails closed: a protection record it cannot trust, or any change between the plan and a
deletion, removes nothing. A spy stands in for the remover wherever nothing may be removed, and
the spy's calls are counted.
"""

from __future__ import annotations

import json
import os
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import pytest
from typer.testing import CliRunner

from mining_pipeline.cli import app
from mining_pipeline.core.datasets import paths
from mining_pipeline.engine.chain.chain_file import load_chain
from mining_pipeline.engine.storage import run_pruning
from mining_pipeline.engine.storage.run_pruning import PruneRefused, execute_prune, plan_prune
from tests.helpers.runs import (
    LITERAL_WORKFLOW,
    literal_operation,
    run_under,
    write_literal_output_with_bindings,
)

REPO_ROOT = Path(__file__).resolve().parents[1]


@dataclass
class Runs:
    work: Path
    config: Path
    monkeypatch: pytest.MonkeyPatch
    roots: dict[str, Path]

    def run(
        self, work_root: str, run_id: str, reads: Path | None = None, by_path: Path | None = None
    ) -> Path:
        inputs: dict[str, object] = {"terrain_run": str(reads)} if reads else {}
        if by_path is not None:
            # A plain path input: the file is bound through the input snapshot alone, as a
            # configuration or native specification naming a file of another run binds it.
            inputs["boundary"] = str(by_path)
        spec = literal_operation(
            self.monkeypatch,
            self.work,
            write_literal_output_with_bindings,
            inputs=inputs,
            name=f"spec-{run_id}",
        )
        manifest, runs_root = run_under(
            self.monkeypatch, self.config, self.work / "roots" / work_root, spec, run_id
        )
        assert not manifest.error, manifest.error
        self.roots[work_root] = runs_root
        return runs_root / run_id

    def root(self, name: str) -> Path:
        return self.work / "roots" / name


class Spy:
    """A remover that removes nothing and records what it was asked to remove."""

    def __init__(self) -> None:
        self.calls: list[Path] = []

    def __call__(self, path: Path) -> None:
        self.calls.append(path)


@pytest.fixture
def runs(project, monkeypatch) -> Runs:
    _config, _register, work = project
    return Runs(work, work / "config" / "areas" / "buduunkhad.json", monkeypatch, {})


def _register(path: Path, *runs: Path, none_delivered: str | None = None) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    entries = [{"run_id": run.name, "what": "test", "run": run.as_posix()} for run in runs]
    document: dict[str, object] = {"licence": "Test", "deliverables": entries}
    if none_delivered is not None:
        document["none_delivered"] = none_delivered
    path.write_text(json.dumps(document), encoding="utf-8")
    return path


def _licences(configuration: Path, *slugs: str) -> None:
    """Declare licences as a configuration does: one licence-level area configuration each, the
    list pruning requires a deliverables register for."""

    for slug in slugs:
        path = configuration / "areas" / f"{slug}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        project = {
            "name": slug,
            "project_code": "T",
            "license_code": "T",
            "data_prefix_code": "T",
            "slug": slug,
        }
        path.write_text(json.dumps({"project": project}), encoding="utf-8")


def _unlistable(monkeypatch: pytest.MonkeyPatch, *folders: Path) -> None:
    """Make listing ``folders`` fail as a folder without read access does."""

    listed = os.scandir
    denied = {paths.comparison_key(str(folder)) for folder in folders}

    def scandir(path=".", *args):
        if paths.comparison_key(os.fspath(path)) in denied:
            raise PermissionError(13, "Access is denied", os.fspath(path))
        return listed(path, *args)

    monkeypatch.setattr(os, "scandir", scandir)


def _build(runs: Runs) -> dict[str, Path]:
    """Work roots a and b are pruned; c is not, and one of its runs binds a run of a."""

    made = {"base": runs.run("a", "base-r1")}
    made["pkg1"] = runs.run("a", "pkg-r1", reads=made["base"])
    made["pkg2"] = runs.run("a", "pkg-r2", reads=made["base"])
    made["old"] = runs.run("a", "old-r1")
    made["dep"] = runs.run("a", "dep-r1")
    made["uses_dep"] = runs.run("a", "uses-dep-r1", reads=made["dep"])
    made["guarded"] = runs.run("a", "guarded-r1")
    made["running"] = runs.run("a", "running-r1")
    made["named"] = runs.run("b", "named-r1")
    made["outside"] = runs.run("c", "outside-r1", reads=made["guarded"])
    specs = runs.work / "specs"
    specs.mkdir()
    (specs / "keep.json").write_text(
        json.dumps({"inputs": {"terrain_run": (made["named"] / "phases" / "02").as_posix()}})
    )
    (specs / "keep.r9.chain.json").write_text(json.dumps({"inputs": {"x": str(made["old"])}}))
    made["register"] = _register(specs / "deliverables" / "test_licence.json", made["named"])
    _licences(specs, "test_licence")
    root_a = runs.roots["a"]
    (root_a / "not-a-run").mkdir()
    (root_a / "not-a-run" / "note.txt").write_text("left alone")
    cache = root_a.parent / "cache" / "blob.bin"
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_bytes(b"cache")
    made["cache"] = cache
    lock = root_a / ".pipeline.lock"
    lock.write_text(
        json.dumps(
            {
                "run_id": "running-r1",
                "pid": os.getpid(),
                "acquired_at": datetime.now(UTC).isoformat(),
            }
        )
    )
    made["lock"] = lock
    if sys.platform == "win32":
        deep = made["old"] / ("d" * 100) / ("e" * 100) / ("f" * 80)
        paths.accessible_path(deep, resolve=False).mkdir(parents=True)
        paths.accessible_path(deep / "deep.bin", resolve=False).write_bytes(b"0" * 1000)
    return made


def _plan(runs: Runs, readers: tuple[Path, ...] | None = None):
    """Prune work roots a and b; every work root of the test is a reader root, as the configured
    work root is when the command runs."""

    roots = [runs.root("a"), runs.root("b")]
    return plan_prune(
        roots,
        keep=["pkg-r2"],
        specifications=[runs.work / "specs"],
        readers=(runs.work / "roots",) if readers is None else readers,
    )


def _decisions(plan) -> dict[str, tuple[str, list[str]]]:
    return {item["run_id"]: (item["decision"], item["reasons"]) for item in plan.as_dict()["runs"]}


def _all_runs_remain(made: dict[str, Path]) -> bool:
    return all(path.exists() for name, path in made.items() if name not in {"lock", "register"})


def test_a_plan_keeps_what_is_wanted_and_all_it_reads(runs):
    made = _build(runs)

    plan = _plan(runs)

    decisions = _decisions(plan)
    assert plan.blockers == []
    assert decisions["pkg-r2"] == ("keep", ["named to keep"])
    assert decisions["base-r1"][0] == "keep"
    assert decisions["base-r1"][1][0].startswith("read by pkg-r2 (")
    assert decisions["named-r1"][0] == "keep"
    assert f"named by {runs.work / 'specs' / 'keep.json'}" in decisions["named-r1"][1]
    assert decisions["guarded-r1"][0] == "keep"
    assert decisions["guarded-r1"][1] == [f"still read by outside-r1 ({runs.roots['c']})"]
    assert decisions["running-r1"][0] == "keep"
    assert decisions["running-r1"][1][0].startswith("running: run running-r1")
    # A chain's record of what one run read is no current specification.
    assert decisions["old-r1"][0] == "delete"
    assert {run_id for run_id, (decision, _) in decisions.items() if decision == "delete"} == {
        "pkg-r1",
        "old-r1",
        "dep-r1",
        "uses-dep-r1",
    }
    order = [run.run_id for run in plan.order]
    assert order.index("uses-dep-r1") < order.index("dep-r1")
    report = plan.as_dict()
    assert report["deletable"] is True
    assert all(item["size_bytes"] > 0 for item in report["runs"])
    assert all(item["seal"]["complete"] for item in report["runs"])
    assert report["left_alone"] == [
        {"folder": str(runs.roots["a"] / "not-a-run"), "reason": "no run manifest beside phases/"}
    ]
    kinds = {Path(item["path"]).name: item["kind"] for item in report["protection_records"]}
    assert kinds["test_licence.json"] == "deliverables register"
    assert kinds["keep.json"] == "specification"
    assert "keep.r9.chain.json" not in kinds
    assert "outside-r1" not in decisions
    assert _all_runs_remain(made)


def test_deleting_removes_only_the_superseded_run_folders_and_logs_each(runs):
    made = _build(runs)
    plan = _plan(runs)
    sizes = {run.run_id: plan.runs[run].size_bytes for run in plan.order}
    log = runs.work / "prune.log"

    done = execute_prune(plan, log)

    assert [item["action"] for item in done] == ["deleted"] * 4
    assert not made["pkg1"].exists() and not made["old"].exists()
    assert not made["dep"].exists() and not made["uses_dep"].exists()
    for name in ("base", "pkg2", "guarded", "running", "named", "outside", "cache", "lock"):
        assert made[name].exists(), name
    assert (runs.roots["a"] / "not-a-run" / "note.txt").exists()
    assert (runs.roots["a"] / ".input-hash-cache.sqlite3").exists()
    lines = [line.split("\t") for line in log.read_text(encoding="utf-8").splitlines()[1:]]
    assert {(fields[1], Path(fields[3]).name, int(fields[2])) for fields in lines} == {
        ("deleted", run_id, size) for run_id, size in sizes.items()
    }
    if sys.platform == "win32":
        assert sizes["old-r1"] > 1000


@pytest.mark.parametrize(
    "damage",
    [
        pytest.param(lambda path: path.write_text('{"deliverables": [', "utf-8"), id="truncated"),
        pytest.param(lambda path: path.write_bytes(b"\xff\xfe not text"), id="not-text"),
        pytest.param(lambda path: path.write_text('{"licence": "Test"}', "utf-8"), id="no-list"),
        pytest.param(lambda path: path.unlink(), id="missing"),
    ],
)
def test_a_damaged_or_missing_register_lists_the_plan_but_refuses_every_deletion(runs, damage):
    made = _build(runs)
    damage(made["register"])
    spy = Spy()

    plan = _plan(runs)

    assert plan.blockers, "a register that cannot be trusted must block deleting"
    assert plan.as_dict()["deletable"] is False
    with pytest.raises(PruneRefused, match="nothing is deleted"):
        execute_prune(plan, runs.work / "p.log", remove=spy)
    assert spy.calls == []
    assert _all_runs_remain(made)


def test_an_unreadable_register_does_not_put_the_runs_it_protects_on_the_list(runs):
    """The audit's case: a valid register protects its run; truncated, it must still refuse."""

    made = _build(runs)
    _register(made["register"], made["named"], made["old"])
    assert _decisions(_plan(runs))["old-r1"][0] == "keep"
    made["register"].write_text('{"deliverables":[', encoding="utf-8")
    spy = Spy()

    plan = _plan(runs)

    assert any("no valid JSON" in reason for reason in plan.blockers)
    with pytest.raises(PruneRefused):
        execute_prune(plan, runs.work / "p.log", remove=spy)
    assert spy.calls == [] and made["old"].exists()


def test_an_oversized_record_refuses_every_deletion(runs, monkeypatch):
    made = _build(runs)
    monkeypatch.setattr(run_pruning, "_LARGEST_RECORD", 20)
    spy = Spy()

    plan = _plan(runs)

    assert any("more than a" in reason for reason in plan.blockers)
    with pytest.raises(PruneRefused):
        execute_prune(plan, runs.work / "p.log", remove=spy)
    assert spy.calls == []
    assert _all_runs_remain(made)


def test_without_any_deliverables_register_nothing_is_deleted(runs):
    made = _build(runs)
    made["register"].unlink()
    made["register"].parent.rmdir()
    spy = Spy()

    plan = _plan(runs)

    assert any("no deliverables register was read" in reason for reason in plan.blockers)
    with pytest.raises(PruneRefused):
        execute_prune(plan, runs.work / "p.log", remove=spy)
    assert spy.calls == []


def _refuses(plan, runs: Runs) -> Spy:
    """Check that ``plan`` cannot delete: it lists blockers and deleting removes nothing."""

    spy = Spy()
    assert plan.blockers and plan.as_dict()["deletable"] is False
    with pytest.raises(PruneRefused, match="nothing is deleted"):
        execute_prune(plan, runs.work / "p.log", remove=spy)
    assert spy.calls == []
    return spy


@pytest.mark.parametrize("decoded", ["null", "[]", '"deliverables"', "0", "true"])
def test_a_register_that_is_no_object_refuses_beside_a_valid_register(runs, decoded):
    """The review's case (REP-08, 16 December 2026): a register reading as JSON null, beside
    another licence's valid register, let the run it had protected reach the remover; a null was
    taken for a read that had already blocked, and the register still counted as read."""

    made = _build(runs)
    specs = runs.work / "specs"
    _register(made["register"], made["named"], made["old"])
    _licences(specs, "other_licence")
    _register(specs / "deliverables" / "other_licence.json", made["dep"])
    assert _decisions(_plan(runs))["old-r1"][0] == "keep"
    made["register"].write_text(decoded, encoding="utf-8")

    plan = _plan(runs)

    assert any("test_licence.json" in reason for reason in plan.blockers)
    _refuses(plan, runs)
    assert made["old"].exists()


def _corrupt_records(run: Path) -> None:
    """Make every record of ``run`` that names what it read unreadable as JSON."""

    for path in [run / "run_manifest.json", *(run / "phases").glob("*/scientific/Operation_*")]:
        path.write_text('{"error"', encoding="utf-8")


@pytest.mark.parametrize("damaged", ["manifest", "every record"])
def test_a_kept_reader_whose_records_cannot_be_read_refuses_every_deletion(runs, damaged):
    """The review's second case (REP-08): a registered reader whose manifest could not be read
    was taken for a run that reads nothing, so the run it read by path went on the list."""

    made = _build(runs)
    read = made["old"] / "phases" / "02" / "literal.csv"
    reader = runs.run("c", "reader-r1", by_path=read)
    for note in (made["old"] / "consumers").glob("*.json"):
        note.unlink()
    _register(made["register"], made["named"], reader)
    assert _decisions(_plan(runs))["old-r1"][0] == "keep"
    if damaged == "manifest":
        (reader / "run_manifest.json").write_text('{"error"', encoding="utf-8")
    else:
        _corrupt_records(reader)

    plan = _plan(runs)

    assert any("reader-r1" in reason and "cannot be traced" in reason for reason in plan.blockers)
    _refuses(plan, runs)
    assert made["old"].exists()


def test_a_licence_whose_register_was_left_out_refuses_every_deletion(runs):
    """The review's third case (REP-08): a licence with no run graph whose register is missing,
    while another licence's register is valid, passed. Each licence the configuration declares
    must have its register read, so a register left out of the scan is found missing."""

    made = _build(runs)
    specs = runs.work / "specs"
    _licences(specs, "standalone")
    standalone = _register(specs / "deliverables" / "standalone.json", made["old"])
    assert _decisions(_plan(runs))["old-r1"][0] == "keep"
    moved = runs.work / "elsewhere" / "standalone.json"
    moved.parent.mkdir()
    standalone.rename(moved)

    plan = _plan(runs)

    assert any(
        "licence standalone" in reason and "deliverables register" in reason
        for reason in plan.blockers
    )
    _refuses(plan, runs)
    assert made["old"].exists()


def test_a_configuration_that_declares_no_licence_refuses_every_deletion(runs):
    made = _build(runs)
    (runs.work / "specs" / "areas" / "test_licence.json").unlink()

    plan = _plan(runs)

    assert any("no licence" in reason for reason in plan.blockers)
    _refuses(plan, runs)
    assert _all_runs_remain(made)


def test_an_empty_register_is_kept_apart_from_missing_protection(runs):
    """A licence that has delivered nothing records an empty register and says why; an empty
    list without the reason reads as a register emptied by mistake and blocks."""

    _build(runs)
    specs = runs.work / "specs"
    _licences(specs, "quiet")
    empty = specs / "deliverables" / "quiet.json"
    empty.write_text(json.dumps({"licence": "Quiet", "deliverables": []}), encoding="utf-8")

    unexplained = _plan(runs)

    assert any(
        "quiet.json" in reason and "none_delivered" in reason for reason in unexplained.blockers
    )
    _refuses(unexplained, runs)

    _register(empty, none_delivered="nothing handed over yet")
    explained = _plan(runs)
    assert explained.blockers == []
    assert _decisions(explained)["old-r1"][0] == "delete"


@pytest.mark.parametrize(
    "graph",
    [
        pytest.param("null", id="null"),
        pytest.param('{"format": "mining-pipeline/run-graph-1", "steps": 3}', id="malformed"),
        pytest.param("of-an-undeclared-licence", id="undeclared-licence"),
    ],
)
def test_a_missing_malformed_or_foreign_graph_refuses_every_deletion(runs, graph):
    made = _build(runs)
    path = runs.work / "specs" / "pipelines" / "test_licence.json"
    path.parent.mkdir()
    if graph == "of-an-undeclared-licence":
        _register(runs.work / "specs" / "deliverables" / "ghost.json", made["named"])
        step = {
            "name": "terrain",
            "config": str(runs.config),
            "workflow": LITERAL_WORKFLOW,
            "spec": str(runs.work / "spec-named-r1.json"),
            "work_root": str(runs.root("b")),
            "run_id_stem": "named",
            "chain": "earlier",
            "run": {"run_id": "named-r1", "runs_root": runs.roots["b"].as_posix()},
        }
        graph = json.dumps(
            {
                "format": "mining-pipeline/run-graph-1",
                "licence": "ghost",
                "folder": runs.work.as_posix(),
                "prefix": "ghost",
                "repository": REPO_ROOT.as_posix(),
                "logs": (runs.work / "graph-logs").as_posix(),
                "steps": [step],
            }
        )
    path.write_text(graph, encoding="utf-8")

    plan = _plan(runs)

    assert any("test_licence.json" in reason or "ghost" in reason for reason in plan.blockers)
    _refuses(plan, runs)
    assert _all_runs_remain(made)


@pytest.mark.parametrize(
    "state",
    [
        pytest.param(None, id="null"),
        pytest.param({"steps": []}, id="steps-no-mapping"),
        pytest.param({"steps": {"package": {"run_id": "old-r1"}}}, id="run-without-root"),
        pytest.param({"steps": {"package": "old-r1"}}, id="step-no-mapping"),
    ],
)
def test_an_incomplete_chain_state_refuses_every_deletion(runs, state):
    """A finished chain's state that reads as null, or whose steps are not what a chain records,
    released the runs the chain made; it now blocks, and the finished-chain rule is kept."""

    made = _build(runs)
    chain, path = _finished_chain(runs)
    if state is not None:
        state = {"chain_file": str(chain), "chain": "x", **state}
    path.write_text(json.dumps(state), encoding="utf-8")

    plan = _plan(runs)

    assert any("chain state" in reason for reason in plan.blockers)
    _refuses(plan, runs)
    assert made["old"].exists()


def _unlistable_cases(runs: Runs, made: dict[str, Path]) -> dict[str, Path]:
    """A registered reader in work root c that read old-r1 by path and left no note, and the
    folders pruning must list to see it or the records protecting the runs."""

    read = made["old"] / "phases" / "02" / "literal.csv"
    reader = runs.run("c", "reader-r1", by_path=read)
    for note in (made["old"] / "consumers").glob("*.json"):
        note.unlink()
    _register(made["register"], made["named"], reader)
    _finished_chain(runs, "dep-r1")
    return {
        "reader-runs-root": runs.roots["c"],
        "reader-phases": reader / "phases",
        "consumer-notes": made["guarded"] / "consumers",
        "configuration-folder": runs.work / "specs" / "deliverables",
        "chain-logs": runs.root("a") / "chains" / "logs",
        "work-root-folder": runs.roots["a"].parent,
    }


@pytest.mark.parametrize(
    "folder",
    [
        "reader-runs-root",
        "reader-phases",
        "consumer-notes",
        "configuration-folder",
        "chain-logs",
        "work-root-folder",
    ],
)
def test_a_folder_that_cannot_be_listed_refuses_every_deletion(runs, monkeypatch, folder):
    """A folder pruning could not list was taken for an empty one, so a reader, a consumer note,
    a register or a chain state in it protected nothing."""

    made = _build(runs)
    folders = _unlistable_cases(runs, made)
    assert _plan(runs).blockers == []
    _unlistable(monkeypatch, folders[folder])

    plan = _plan(runs)

    assert any("cannot be listed" in reason for reason in plan.blockers), plan.blockers
    _refuses(plan, runs)
    assert _all_runs_remain(made)


def test_a_stale_register_or_graph_refuses_every_deletion(runs):
    made = _build(runs)
    gone = runs.roots["a"] / "gone-r1"
    _register(made["register"], made["named"], gone)
    spy = Spy()

    stale_register = _plan(runs)

    assert any("the register is stale" in reason for reason in stale_register.blockers)
    with pytest.raises(PruneRefused):
        execute_prune(stale_register, runs.work / "p.log", remove=spy)

    _register(made["register"], made["named"])
    graph = runs.work / "specs" / "pipelines" / "other_licence.json"
    graph.parent.mkdir()
    step = {
        "name": "terrain",
        "config": str(runs.config),
        "workflow": LITERAL_WORKFLOW,
        "spec": str(runs.work / "spec-base-r1.json"),
        "work_root": str(runs.root("a")),
        "run_id_stem": "base",
        "chain": "earlier",
        "run": {"run_id": "gone-r1", "runs_root": runs.roots["a"].as_posix()},
    }
    document = {
        "format": "mining-pipeline/run-graph-1",
        "licence": "other_licence",
        "folder": runs.work.as_posix(),
        "prefix": "other",
        "repository": REPO_ROOT.as_posix(),
        "logs": (runs.work / "graph-logs").as_posix(),
        "steps": [step],
    }
    graph.write_text(json.dumps(document), encoding="utf-8")

    stale_graph = _plan(runs)

    assert any("the graph is stale" in reason for reason in stale_graph.blockers)
    # The graph's licence has no register beside the one read: that register is missing.
    assert any("other_licence.json) was not read" in reason for reason in stale_graph.blockers)
    with pytest.raises(PruneRefused):
        execute_prune(stale_graph, runs.work / "p.log", remove=spy)
    assert spy.calls == []
    assert _all_runs_remain(made)


def test_a_record_changed_after_the_plan_refuses_every_deletion(runs):
    made = _build(runs)
    plan = _plan(runs)
    assert "old-r1" in {run.run_id for run in plan.order}
    # A run made after the plan reads a planned deletion, and the register now names it.
    reader = runs.run("b", "brand-new-r1", reads=made["pkg1"])
    _register(made["register"], made["named"], reader)
    spy = Spy()

    with pytest.raises(PruneRefused, match="changed after it was made") as refused:
        execute_prune(plan, runs.work / "p.log", remove=spy)

    assert "test_licence.json changed" in str(refused.value)
    assert "pkg-r1 is kept now" in str(refused.value)
    assert spy.calls == []
    assert _all_runs_remain(made)


def test_a_reader_bound_after_the_plan_refuses_every_deletion(runs):
    made = _build(runs)
    plan = _plan(runs)
    runs.run("c", "late-r1", reads=made["old"])
    spy = Spy()

    with pytest.raises(PruneRefused, match="old-r1 is kept now") as refused:
        execute_prune(plan, runs.work / "p.log", remove=spy)

    assert "late-r1" in str(refused.value)
    assert spy.calls == []
    assert _all_runs_remain(made)


def test_a_change_during_the_deletions_stops_them(runs):
    made = _build(runs)
    plan = _plan(runs)
    calls: list[Path] = []

    def remove_then_change(path: Path) -> None:
        calls.append(path)
        paths.remove_tree(path)
        if len(calls) == 1:
            _register(made["register"], made["named"], made["dep"])

    done = execute_prune(plan, runs.work / "p.log", remove=remove_then_change)

    assert len(calls) == 1
    assert [item["action"] for item in done] == ["deleted", "refused", "refused", "refused"]
    assert all("nothing more is deleted" in item["detail"] for item in done[1:])
    assert sum(1 for name in ("pkg1", "old", "dep", "uses_dep") if made[name].exists()) == 3


def test_a_run_read_by_path_from_another_work_root_leaves_a_note_that_keeps_it(runs):
    made = _build(runs)
    read = made["old"] / "phases" / "02" / "literal.csv"
    reader = runs.run("c", "reader-r1", by_path=read)

    notes = list((made["old"] / "consumers").glob("*.json"))
    assert len(notes) == 1
    assert json.loads(notes[0].read_text(encoding="utf-8"))["run_id"] == "reader-r1"
    unreadable = made["old"] / "consumers" / "unreadable.json"
    unreadable.write_text("{", encoding="utf-8")

    # Only the roots pruned are given: the note alone leads to the reader's runs root, which is
    # then read for readers, and blocks since it lies outside the roots and the reader roots.
    plan = _plan(runs, readers=())

    decisions = _decisions(plan)
    assert decisions["old-r1"][0] == "keep"
    assert decisions["old-r1"][1][0] == f"still read by reader-r1 ({runs.roots['c']})"
    assert runs.roots["c"] in plan.known_roots
    assert any(
        str(runs.roots["c"]) in reason and "outside the roots" in reason for reason in plan.blockers
    )
    # A note that cannot be read stands for a consumer that may still bind the run. It is named by
    # its own path, inside the run it protects, which was once taken for the run itself and so
    # protected nothing.
    paths.remove_tree(reader)
    spy = Spy()
    plan = _plan(runs)
    assert _decisions(plan)["old-r1"][0] == "keep"
    (reason,) = _decisions(plan)["old-r1"][1]
    assert "unreadable.json" in reason and "left a consumer note" in reason
    execute_prune(plan, runs.work / "p.log", remove=spy)
    assert made["old"] not in spy.calls


def _legacy_reader(runs: Runs, made: dict[str, Path], run_id: str = "reader-r1") -> Path:
    """A run in work root c that read a file of old-r1 by its path alone and, as runs made before
    14 December 2026 did, left no note in it; nothing registers or names it."""

    reader = runs.run("c", run_id, by_path=made["old"] / "phases" / "02" / "literal.csv")
    for note in (made["old"] / "consumers").glob("*.json"):
        note.unlink()
    return reader


def test_an_unregistered_legacy_reader_in_a_reader_root_keeps_what_it_read(runs):
    """REP-09: a reader without a note, registered nowhere, outside the roots pruned, lost its
    parent. Every runs root of the reader roots is read for readers, so its own records find it;
    no sealed run is changed to find it."""

    made = _build(runs)
    reader = _legacy_reader(runs, made)
    sealed = {path: path.read_bytes() for path in reader.rglob("*") if path.is_file()}

    plan = _plan(runs)

    assert plan.blockers == []
    assert _decisions(plan)["old-r1"] == ("keep", [f"still read by reader-r1 ({runs.roots['c']})"])
    assert str(runs.work / "roots") in plan.as_dict()["reader_roots"]
    spy = Spy()
    execute_prune(plan, runs.work / "p.log", remove=spy)
    assert made["old"] not in spy.calls
    assert {path: path.read_bytes() for path in reader.rglob("*") if path.is_file()} == sealed
    assert not list((made["old"] / "consumers").glob("*.json"))


def test_a_reader_outside_every_root_given_is_the_stated_limit(runs):
    """What the reader roots do not hold, and nothing names, is not seen: the limit the command
    lifts by reading the configured work root (``MINING_PIPELINE_WORK_ROOT``) as a reader root."""

    made = _build(runs)
    _legacy_reader(runs, made)
    for note in (made["guarded"] / "consumers").glob("*.json"):
        note.unlink()

    plan = _plan(runs, readers=())

    assert plan.blockers == []
    assert runs.roots["c"] not in plan.known_roots
    assert _decisions(plan)["old-r1"][0] == "delete"


def test_a_reader_root_that_is_no_folder_refuses_every_deletion(runs):
    made = _build(runs)

    plan = _plan(runs, readers=(runs.work / "roots", runs.work / "nowhere"))

    assert any("reader root" in reason and "nowhere" in reason for reason in plan.blockers)
    _refuses(plan, runs)
    assert _all_runs_remain(made)


def test_a_legacy_reader_made_after_the_plan_refuses_every_deletion(runs):
    """A reader leaving no note that appears after the plan is found when the plan is made
    again, so nothing is deleted."""

    made = _build(runs)
    plan = _plan(runs)
    assert "old-r1" in {run.run_id for run in plan.order}
    _legacy_reader(runs, made, "late-r1")
    spy = Spy()

    with pytest.raises(PruneRefused, match="old-r1 is kept now") as refused:
        execute_prune(plan, runs.work / "p.log", remove=spy)

    assert "late-r1" in str(refused.value)
    assert spy.calls == []
    assert _all_runs_remain(made)


def test_the_prune_command_reads_the_configured_work_root_for_readers(runs, monkeypatch):
    made = _build(runs)
    _legacy_reader(runs, made)
    monkeypatch.chdir(runs.work)
    monkeypatch.setenv("MINING_PIPELINE_WORK_ROOT", str(runs.work / "roots"))
    arguments = ["runs", "prune", str(runs.root("a")), str(runs.root("b")), "--keep", "pkg-r2"]
    arguments += ["--specs", str(runs.work / "specs")]

    listed = CliRunner().invoke(app, arguments)

    assert listed.exit_code == 0, listed.output
    report = json.loads(listed.stdout)
    assert report["reader_roots"] == [str(runs.work / "roots")]
    old = next(item for item in report["runs"] if item["run_id"] == "old-r1")
    assert old["decision"] == "keep" and "reader-r1" in old["reasons"][0]


def test_a_registered_reader_in_another_work_root_keeps_what_it_read_by_path(runs):
    """A reader made before readers left notes for files they read by path is still found: its
    register names it, and its records name the file it read."""

    made = _build(runs)
    read = made["old"] / "phases" / "02" / "literal.csv"
    reader = runs.run("c", "reader-r1", by_path=read)
    for note in (made["old"] / "consumers").glob("*.json"):
        note.unlink()
    _register(made["register"], made["named"], reader)

    plan = _plan(runs)

    decisions = _decisions(plan)
    assert decisions["old-r1"][0] == "keep"
    assert decisions["old-r1"][1] == [f"read by reader-r1 ({runs.roots['c']})"]
    assert runs.roots["c"] in plan.known_roots


def test_a_running_chain_keeps_the_runs_it_made_and_its_state_must_be_readable(runs):
    made = _build(runs)
    logs = runs.root("a") / "chains" / "logs"
    logs.mkdir(parents=True)
    chain = logs.parent / "x.json"
    step = {
        "name": "package",
        "config": str(runs.config),
        "workflow": LITERAL_WORKFLOW,
        "spec": str(runs.work / "spec-base-r1.json"),
        "work_root": str(runs.root("c")),
        "run_id_stem": "later",
    }
    chain.write_text(json.dumps({"code": {"repository": str(REPO_ROOT)}, "steps": [step]}))
    state = logs / "x.state.json"
    state.write_text(
        json.dumps(
            {
                "chain_file": str(chain),
                "steps": {
                    "package": {"run_id": "old-r1", "runs_root": str(runs.roots["a"])},
                },
            }
        ),
        encoding="utf-8",
    )
    lock = logs / "x.lock"
    lock.write_text(
        json.dumps({"pid": os.getpid(), "acquired_at": datetime.now(UTC).isoformat()}),
        encoding="utf-8",
    )

    plan = _plan(runs)

    assert _decisions(plan)["old-r1"] == (
        "keep",
        ["made by step package of chain x, which is running"],
    )
    kinds = {Path(item["path"]).name: item["kind"] for item in plan.as_dict()["protection_records"]}
    assert kinds["x.state.json"] == "chain state" and kinds["x.json"] == "chain file"

    state.write_text("{", encoding="utf-8")
    spy = Spy()
    unreadable = _plan(runs)
    assert any("chain state" in reason for reason in unreadable.blockers)
    with pytest.raises(PruneRefused):
        execute_prune(unreadable, runs.work / "p.log", remove=spy)
    assert spy.calls == []
    assert made["old"].exists()


def _finished_chain(runs: Runs, run_id: str = "old-r1") -> tuple[Path, Path]:
    """A chain that finished without being recorded: its state in a chains folder under the roots
    names the run its step made, and no lock is held. Returns the chain file and the state."""

    logs = runs.root("a") / "chains" / "logs"
    logs.mkdir(parents=True)
    chain = logs.parent / "x.json"
    chain.write_text(json.dumps({"steps": []}), encoding="utf-8")
    state = logs / "x.state.json"
    state.write_text(
        json.dumps(
            {
                "chain_file": str(chain),
                "chain": "x",
                "steps": {"package": {"run_id": run_id, "runs_root": str(runs.roots["a"])}},
            }
        ),
        encoding="utf-8",
    )
    return chain, state


def test_a_finished_chains_runs_stay_while_its_chain_file_exists_recorded_or_not(runs):
    """REP-08, the owner's decision of 15 December 2026: superseded is not disposable, so a run a
    finished chain made stays, though no register, graph or specification names it, for as long
    as the chain file exists."""

    made = _build(runs)
    chain, state = _finished_chain(runs)

    plan = _plan(runs)

    assert plan.blockers == []
    assert _decisions(plan)["old-r1"] == (
        "keep",
        [f"made by step package of chain x, whose chain file {chain} is present"],
    )
    kinds = {Path(item["path"]).name: item["kind"] for item in plan.as_dict()["protection_records"]}
    assert kinds["x.state.json"] == "chain state" and kinds["x.json"] == "chain file"
    spy = Spy()
    execute_prune(plan, runs.work / "p.log", remove=spy)
    assert made["old"] not in spy.calls

    state.write_text("{", encoding="utf-8")
    unreadable = _plan(runs)
    assert any("chain state" in reason for reason in unreadable.blockers)
    with pytest.raises(PruneRefused):
        execute_prune(unreadable, runs.work / "p.log", remove=spy)


def test_removing_a_finished_chains_file_releases_its_runs_and_its_return_stops_the_deletion(runs):
    made = _build(runs)
    chain, _state = _finished_chain(runs)
    held = chain.read_bytes()
    chain.unlink()

    plan = _plan(runs)

    assert plan.blockers == []
    assert _decisions(plan)["old-r1"][0] == "delete"
    assert any("is gone, so the runs its chain made are released" in w for w in plan.warnings)
    # The chain file returns after the plan was made: the plan no longer holds, so nothing is
    # deleted.
    chain.write_bytes(held)
    spy = Spy()
    with pytest.raises(PruneRefused, match="chain file"):
        execute_prune(plan, runs.work / "p.log", remove=spy)
    assert spy.calls == []
    assert made["old"].exists()


@pytest.mark.skipif(sys.platform != "win32", reason="junctions are a Windows folder link")
def test_a_junction_inside_a_deleted_run_is_removed_without_entering_it(runs):
    import _winapi

    made = _build(runs)
    elsewhere = runs.work / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "keep.txt").write_text("not the run's", encoding="utf-8")
    _winapi.CreateJunction(str(elsewhere), str(made["old"] / "linked"))
    plan = _plan(runs)
    assert any("linked is a link inside run folder" in warning for warning in plan.warnings)

    done = {Path(item["run"]).name: item["action"] for item in execute_prune(plan, runs.work / "p")}

    assert done["old-r1"] == "deleted"
    assert not made["old"].exists()
    assert (elsewhere / "keep.txt").read_text(encoding="utf-8") == "not the run's"


def test_an_incomplete_run_is_reported_and_kept_runs_are_flagged(runs):
    made = _build(runs)
    missing = made["named"] / "phases" / "02" / "literal.csv"
    missing.unlink()

    plan = _plan(runs)

    entry = next(item for item in plan.as_dict()["runs"] if item["run_id"] == "named-r1")
    assert entry["seal"]["complete"] is False
    assert entry["seal"]["missing"] == ["phases/02/literal.csv"]
    assert entry["seal"]["checked_by"] == "presence and size"
    assert any(
        "kept run" in warning and "named-r1" in warning and "1 of" in warning
        for warning in plan.warnings
    )
    assert made["named"].exists() and not missing.exists()


def test_a_chain_keeps_the_latest_successful_run_of_each_step(runs):
    made = _build(runs)
    failed = runs.roots["a"] / "pkg-r3"
    (failed / "phases").mkdir(parents=True)
    (failed / "run_manifest.json").write_text("{}")
    names_old = runs.work / "names-old.json"
    names_old.write_text(json.dumps({"inputs": {"terrain_run": str(made["old"])}}))
    chain_path = runs.work / "chain.json"
    step = {
        "name": "package",
        "config": str(runs.config),
        "workflow": LITERAL_WORKFLOW,
        "spec": str(names_old),
        "work_root": str(runs.root("a")),
        "run_id_stem": "pkg",
    }
    chain_path.write_text(json.dumps({"code": {"repository": str(REPO_ROOT)}, "steps": [step]}))

    plan = plan_prune([runs.root("a")], chains=[load_chain(chain_path)])

    decisions = _decisions(plan)
    assert decisions["pkg-r2"] == ("keep", ["latest successful run of step package of chain chain"])
    assert decisions["pkg-r3"][0] == "delete"
    assert decisions["pkg-r1"][0] == "delete"
    assert decisions["old-r1"] == ("keep", [f"named by {names_old}"])


def test_roots_inside_a_run_and_unknown_runs_are_refused(runs):
    made = _build(runs)

    with pytest.raises(ValueError, match="inside a run folder"):
        plan_prune([made["pkg2"] / "phases"])
    with pytest.raises(ValueError, match="no run of that id"):
        plan_prune([runs.root("a")], keep=["missing-r1"])


def test_the_prune_command_lists_by_default_and_deletes_on_request(runs, monkeypatch):
    made = _build(runs)
    # The command always reads the current folder's config/; the test's own is the fixture's,
    # whose licence must have its register too.
    monkeypatch.chdir(runs.work)
    _register(
        runs.work / "config" / "deliverables" / "buduunkhad.json",
        none_delivered="the test project delivers nothing",
    )
    arguments = ["runs", "prune", str(runs.root("a")), str(runs.root("b")), "--keep", "pkg-r2"]
    arguments += ["--specs", str(runs.work / "specs"), "--readers", str(runs.work / "roots")]
    runner = CliRunner()

    listed = runner.invoke(app, arguments)

    assert listed.exit_code == 0, listed.output
    report = json.loads(listed.stdout)
    assert report["dry_run"] is True and report["to_delete"]["runs"] == 4
    assert made["pkg1"].exists()

    log = runs.work / "deleted.log"
    deleted = runner.invoke(app, [*arguments, "--delete", "--log", str(log)])

    assert deleted.exit_code == 0, deleted.output
    report = json.loads(deleted.stdout)
    assert report["log"] == str(log)
    assert sorted(Path(item["run"]).name for item in report["deletions"]) == [
        "dep-r1",
        "old-r1",
        "pkg-r1",
        "uses-dep-r1",
    ]
    assert not made["pkg1"].exists() and made["pkg2"].exists()


def test_the_prune_command_deletes_nothing_with_an_unreadable_register(runs, monkeypatch):
    made = _build(runs)
    monkeypatch.chdir(runs.work)
    made["register"].write_text("{", encoding="utf-8")
    arguments = ["runs", "prune", str(runs.root("a")), str(runs.root("b")), "--keep", "pkg-r2"]
    arguments += ["--specs", str(runs.work / "specs")]

    listed = CliRunner().invoke(app, arguments)
    deleted = CliRunner().invoke(app, [*arguments, "--delete", "--log", str(runs.work / "d.log")])

    assert listed.exit_code == 0 and json.loads(listed.stdout)["deletable"] is False
    assert deleted.exit_code == 2
    assert "PruneRefused" in deleted.output
    assert _all_runs_remain(made)


def _shared_database(runs: Runs) -> dict[str, Path]:
    """One licence's drill database read by two others' packages, one through its folder and
    one through a file named by path, and a ranking across licences reading the first package;
    the ranking alone is registered, and no run reads the unrelated run."""

    made = {"db": runs.run("nu", "db-r1")}
    made["bkh"] = runs.run("bkh", "bkh-pkg-r1", reads=made["db"])
    made["nkh"] = runs.run(
        "nkh", "nkh-pkg-r1", by_path=made["db"] / "phases" / "02" / "literal.csv"
    )
    made["ranking"] = runs.run("rank", "ranking-r1", reads=made["bkh"])
    made["unrelated"] = runs.run("nu", "other-r1")
    specs = runs.work / "specs"
    made["register"] = _register(specs / "deliverables" / "test_licence.json", made["ranking"])
    return made


def test_the_impact_of_a_changed_run_reaches_every_reader_in_every_work_root(runs, monkeypatch):
    """A plan within one licence's graph missed the packages and ranking of other licences
    reading its drill database (REP-13); the impact view lists them all, by folder and by file,
    with the register that names the ranking, and changes nothing."""

    from mining_pipeline.engine.storage.run_impact import plan_impact

    made = _shared_database(runs)
    spy = Spy()
    monkeypatch.setattr(run_pruning.paths, "remove_tree", spy)
    before = {path: path.stat().st_mtime_ns for path in runs.work.rglob("*") if path.is_file()}

    report = plan_impact(["db-r1"], [runs.work / "roots"], specifications=[runs.work / "specs"])

    readers = {item["run_id"]: item for item in report["readers"]}
    assert set(readers) == {"bkh-pkg-r1", "nkh-pkg-r1", "ranking-r1"}
    assert readers["ranking-r1"]["reads_through"] == ["db-r1", "bkh-pkg-r1"]
    assert readers["ranking-r1"]["named_by"] == [made["register"].as_posix()]
    assert all(item["disposition"] is None for item in readers.values())
    assert "without_disposition" not in report
    assert spy.calls == []
    after = {path: path.stat().st_mtime_ns for path in runs.work.rglob("*") if path.is_file()}
    assert after == before


def test_each_reader_needs_a_disposition_and_a_hold_keeps_its_reading(runs):
    from mining_pipeline.engine.storage.run_impact import plan_impact

    made = _shared_database(runs)
    hold = "kept on the database it was delivered with, as a comparison"

    report = plan_impact(
        ["db-r1"],
        [runs.work / "roots"],
        specifications=[runs.work / "specs"],
        dispositions={"ranking-r1": hold, str(made["nkh"]): "refresh", "gone-r1": "x"},
    )

    assert report["without_disposition"] == [made["bkh"].as_posix()]
    assert report["dispositions_naming_no_reader"] == ["gone-r1"]
    readers = {item["run_id"]: item for item in report["readers"]}
    assert readers["ranking-r1"]["disposition"] == hold
    # A hold refreshes nothing: the ranking still names the run it read, as it was.
    recorded = json.loads((made["ranking"] / "run_manifest.json").read_text(encoding="utf-8"))
    assert recorded["phases"][0]["facts"]["sealed_run_inputs"]["terrain_run"]["run_id"] == (
        "bkh-pkg-r1"
    )


def test_a_reader_outside_the_roots_given_is_found_through_its_note(runs):
    from mining_pipeline.engine.storage.run_impact import plan_impact

    made = _shared_database(runs)

    report = plan_impact(["db-r1"], [runs.root("nu")], specifications=[runs.work / "specs"])

    readers = {item["run_id"] for item in report["readers"]}
    # The notes lead to the readers' runs roots, which are read for their readers in turn (the
    # ranking among them); since they lie outside the roots given, the report says so.
    assert {"bkh-pkg-r1", "nkh-pkg-r1", "ranking-r1"} <= readers
    assert any(
        str(runs.roots["bkh"]) in warning and "outside the roots" in warning
        for warning in report["warnings"]
    )
    assert made["ranking"].exists()


def test_the_impact_command_fails_while_a_reader_has_no_disposition(runs, tmp_path):
    _shared_database(runs)
    dispositions = tmp_path / "dispositions.json"
    dispositions.write_text(json.dumps({"ranking-r1": "hold"}), encoding="utf-8")
    command = ["runs", "impact", str(runs.work / "roots"), "--run", "db-r1"]
    command += ["--specs", str(runs.work / "specs")]

    listed = CliRunner().invoke(app, command)
    judged = CliRunner().invoke(app, [*command, "--dispositions", str(dispositions)])

    assert listed.exit_code == 0, listed.output
    assert judged.exit_code == 1 and "without_disposition" in judged.output
