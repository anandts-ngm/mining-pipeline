"""Pruning keeps every run something wanted reads and deletes only superseded run folders."""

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
from mining_pipeline.engine.storage.run_pruning import execute_prune, plan_prune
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

    def run(self, work_root: str, run_id: str, reads: Path | None = None) -> Path:
        inputs = {"terrain_run": str(reads)} if reads else {}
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


@pytest.fixture
def runs(project, monkeypatch) -> Runs:
    _config, _register, work = project
    return Runs(work, work / "config" / "areas" / "buduunkhad.json", monkeypatch, {})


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


def _decisions(plan) -> dict[str, tuple[str, list[str]]]:
    return {item["run_id"]: (item["decision"], item["reasons"]) for item in plan.as_dict()["runs"]}


def test_a_plan_keeps_what_is_wanted_and_all_it_reads(runs):
    made = _build(runs)

    plan = plan_prune(
        [runs.root("a"), runs.root("b")], keep=["pkg-r2"], specifications=[runs.work / "specs"]
    )

    decisions = _decisions(plan)
    assert decisions["pkg-r2"] == ("keep", ["named to keep"])
    assert decisions["base-r1"][0] == "keep"
    assert decisions["base-r1"][1][0].startswith("read by pkg-r2 (")
    assert decisions["named-r1"] == ("keep", [f"named by {runs.work / 'specs' / 'keep.json'}"])
    assert decisions["guarded-r1"][0] == "keep"
    assert "outside-r1" in decisions["guarded-r1"][1][0]
    assert "left a consumer note" in decisions["guarded-r1"][1][0]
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
    assert all(item["size_bytes"] > 0 for item in report["runs"])
    assert report["left_alone"] == [
        {"folder": str(runs.roots["a"] / "not-a-run"), "reason": "no run manifest beside phases/"}
    ]
    assert "outside-r1" not in decisions
    assert all(path.exists() for name, path in made.items() if name != "lock")


def test_deleting_removes_only_the_superseded_run_folders_and_logs_each(runs):
    made = _build(runs)
    plan = plan_prune(
        [runs.root("a"), runs.root("b")], keep=["pkg-r2"], specifications=[runs.work / "specs"]
    )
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


def test_a_run_bound_after_the_plan_is_refused(runs):
    made = _build(runs)
    plan = plan_prune([runs.root("a"), runs.root("b")], keep=["pkg-r2"])
    runs.run("c", "late-r1", reads=made["old"])

    done = {Path(item["run"]).name: item for item in execute_prune(plan, runs.work / "p.log")}

    assert done["old-r1"]["action"] == "refused"
    assert "late-r1" in done["old-r1"]["detail"] and "still binds it" in done["old-r1"]["detail"]
    assert made["old"].exists()
    assert done["pkg-r1"]["action"] == "deleted"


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


def test_the_prune_command_lists_by_default_and_deletes_on_request(runs):
    made = _build(runs)
    arguments = ["runs", "prune", str(runs.root("a")), str(runs.root("b")), "--keep", "pkg-r2"]
    arguments += ["--specs", str(runs.work / "specs")]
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
