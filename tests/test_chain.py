"""A run chain runs its steps one at a time through the run lifecycle, unattended.

Most tests run each step in this process (``InProcess``) so the literal operation stands in for a
real one; one runs real ``mining-pipeline run`` processes end to end.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest
from typer.testing import CliRunner

from mining_pipeline.cli import app
from mining_pipeline.engine.chain.chain_file import GIB, Chain, load_chain
from mining_pipeline.engine.chain.code import freeze, locate_code, prepare_code, resolve_commit
from mining_pipeline.engine.chain.runner import StepCommand, chain_status, run_chain
from mining_pipeline.engine.processes import Finished
from mining_pipeline.engine.storage.run_manifest import run_consumers
from mining_pipeline.pipeline import load_project, run_pipeline
from tests.helpers.runs import (
    LITERAL_WORKFLOW,
    literal_operation,
    run_under,
    write_literal_output_with_bindings,
)
from tests.helpers.terrain_operation import terrain_operation

REPO_ROOT = Path(__file__).resolve().parents[1]
WORK_ROOT_ENV = "MINING_PIPELINE_WORK_ROOT"


class InProcess:
    """Runs each step's run in this process, under the step's work root."""

    def __init__(self, monkeypatch, *, fail: tuple[str, ...] = ()) -> None:
        self.monkeypatch, self.fail = monkeypatch, fail
        self.commands: list[StepCommand] = []

    def __call__(self, command: StepCommand, poll_seconds: float, on_poll) -> Finished:
        self.commands.append(command)
        if command.run_id.startswith(self.fail):
            command.stderr.parent.mkdir(parents=True, exist_ok=True)
            command.stderr.write_text("RuntimeError: the step failed on purpose\n")
            return Finished(1, None)
        with self.monkeypatch.context() as patch:
            patch.setenv(WORK_ROOT_ENV, command.env[WORK_ROOT_ENV])
            config, register = load_project(command.config)
            manifest = run_pipeline(
                config,
                register,
                workflow=command.workflow,
                spec=command.spec,
                run_id=command.run_id,
            )
        on_poll(2 * 1024**2)
        return Finished(1 if manifest.error else 0, 3 * 1024**2)


class Setup:
    def __init__(self, project, monkeypatch) -> None:
        config, _register, work = project
        self.work = work
        self.config = work / "config" / "areas" / "buduunkhad.json"
        self.spec = literal_operation(monkeypatch, work, write_literal_output_with_bindings)
        self.monkeypatch = monkeypatch
        assert config.base_dir == work

    def work_root(self, name: str) -> Path:
        return self.work / "roots" / name

    def step(self, name: str, **extra) -> dict:
        return {
            "name": name,
            "config": str(self.config),
            "workflow": LITERAL_WORKFLOW,
            "spec": str(self.spec),
            "work_root": str(self.work_root(name)),
            "run_id_stem": f"lit-{name}",
            **extra,
        }

    def chain(self, steps: list[dict], **extra) -> Chain:
        path = self.work / "chains" / "test-chain.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        document = {"code": {"repository": str(REPO_ROOT)}, "steps": steps, **extra}
        path.write_text(json.dumps(document), encoding="utf-8")
        return load_chain(path)

    def runs_root(self, name: str) -> Path:
        with self.monkeypatch.context() as patch:
            patch.setenv(WORK_ROOT_ENV, str(self.work_root(name)))
            return load_project(self.config)[0].runs_root


@pytest.fixture
def setup(project, monkeypatch) -> Setup:
    return Setup(project, monkeypatch)


def _never_wait(_seconds: float) -> None:
    raise AssertionError("the chain waited")


def _status_lines(chain: Chain) -> list[str]:
    return chain.status_log.read_text(encoding="utf-8").splitlines()


def test_steps_run_in_order_numbered_and_reading_the_runs_of_earlier_steps(setup, monkeypatch):
    first_root = setup.runs_root("first")
    (first_root / "lit-first-r1").mkdir(parents=True)
    (first_root / "lit-first-r1x").mkdir()
    chain = setup.chain(
        [
            setup.step("first"),
            setup.step("second", inputs={"terrain_run": {"step": "first"}}),
            setup.step("3d", needs=["second"]),
        ]
    )
    launch = InProcess(monkeypatch)

    summary = run_chain(chain, launcher=launch, sleep=_never_wait)

    assert (summary["succeeded"], summary["failed"], summary["skipped"]) == (3, 0, 0)
    run_ids = [command.run_id for command in launch.commands]
    assert run_ids == ["lit-first-r2", "lit-second-r1", "lit-3d-r1"]
    first, second = launch.commands[0], launch.commands[1]
    assert first.spec == setup.spec
    # The reference became the first step's actual run folder, in an invocation beside the spec.
    assert second.spec == setup.spec.with_name("literal-operation.lit-second-r1.chain.json")
    written = json.loads(second.spec.read_text(encoding="utf-8"))
    assert written["inputs"]["terrain_run"] == (first_root / "lit-first-r2").as_posix()
    second_root = setup.runs_root("second")
    assert run_consumers(first_root, "lit-first-r2") == (
        (second_root / "lit-second-r1").resolve().as_posix(),
    )
    assert first.env[WORK_ROOT_ENV] == str(setup.work_root("first"))
    assert first.env["PYTHONPATH"] == str(REPO_ROOT / "src")
    assert first.argv[1:4] == ("-m", "mining_pipeline.cli", "run")

    lines = _status_lines(chain)
    assert any("test-chain/first lit-first-r2: started with" in line for line in lines)
    assert any(
        "test-chain/3d lit-3d-r1: exited with code 0" in line and "peak memory 0.00 GB" in line
        for line in lines
    )
    assert lines[-1].endswith("test-chain: done: 3 succeeded, 0 failed, 0 skipped")
    assert (chain.logs / "lit-first-r2.memory.txt").read_text(encoding="utf-8").count("peak") == 1

    status = chain_status(chain)
    assert status["running"] is False
    assert [(step["step"], step["run_id"], step["state"]) for step in status["steps"]] == [
        ("first", "lit-first-r2", "succeeded"),
        ("second", "lit-second-r1", "succeeded"),
        ("3d", "lit-3d-r1", "succeeded"),
    ]
    assert all(step["minutes"] is not None for step in status["steps"])
    assert status["steps"][0]["peak_memory_bytes"] == 3 * 1024**2


def test_a_chain_keeps_the_machine_awake_while_its_steps_run(setup, monkeypatch):
    """Idle sleep paused a chain left overnight for 12.6 hours on 17 November 2026: the runner
    holds the system awake from its first step to its last, then lets it sleep again."""

    from mining_pipeline.engine import processes

    events: list[str] = []

    class Awake:
        def __enter__(self):
            events.append("awake")

        def __exit__(self, *exc):
            events.append("may sleep")

    monkeypatch.setattr("mining_pipeline.engine.chain.runner.keep_awake", Awake)
    chain = setup.chain([setup.step("first"), setup.step("second")])
    launch = InProcess(monkeypatch)

    def launching(command, *args, **kwargs):
        events.append(f"step {command.run_id}")
        return launch(command, *args, **kwargs)

    run_chain(chain, launcher=launching, sleep=_never_wait)
    assert events[0] == "awake" and events[-1] == "may sleep"
    assert [event for event in events if event.startswith("step")] == [
        "step lit-first-r1",
        "step lit-second-r1",
    ]
    # Off Windows the request is nothing; on Windows it is the thread's execution state.
    with processes.keep_awake():
        pass


def test_a_failed_step_skips_its_dependants_and_the_rest_still_run(setup, monkeypatch):
    chain = setup.chain(
        [
            setup.step("first"),
            setup.step("second", inputs={"terrain_run": {"step": "first"}}),
            setup.step("third", needs=["second"]),
            setup.step("other"),
        ]
    )

    summary = run_chain(chain, launcher=InProcess(monkeypatch, fail=("lit-first",)))

    states = {step["step"]: (step["state"], step["reason"]) for step in summary["steps"]}
    assert states["first"][0] == "failed"
    assert "exit code 1: RuntimeError: the step failed on purpose" in states["first"][1]
    assert states["second"] == ("skipped", "prerequisite first (lit-first-r1) failed")
    assert states["third"] == ("skipped", "prerequisite second skipped")
    assert states["other"][0] == "succeeded"
    lines = _status_lines(chain)
    assert any(
        line.endswith("test-chain/second: skipped, prerequisite first (lit-first-r1) failed")
        for line in lines
    )


def test_steps_are_chosen_by_their_names_as_text(setup):
    chain = setup.chain(
        [
            setup.step("magnetics"),
            setup.step("3d", needs=["magnetics"]),
            setup.step("3d-area-1", needs=["magnetics"]),
            setup.step("package"),
        ]
    )

    def names(**selection) -> list[str]:
        return [step.name for step in chain.select(**selection)]

    assert names(only=["magnetics,3d"]) == ["magnetics", "3d"]
    assert names(only=["3d*"]) == ["3d", "3d-area-1"]
    assert names(only=["package", "3d"]) == ["3d", "package"]
    assert names(start="3d-area-1") == ["3d-area-1", "package"]
    assert names() == ["magnetics", "3d", "3d-area-1", "package"]
    with pytest.raises(ValueError, match="no step matches '3'"):
        chain.select(only=["magnetics,3"])
    with pytest.raises(ValueError, match="no step is named"):
        chain.select(start="4d")
    with pytest.raises(ValueError, match="either by name or"):
        chain.select(only=["3d"], start="3d")


def test_a_step_not_chosen_stands_for_its_latest_successful_run(setup, monkeypatch):
    chain = setup.chain(
        [
            setup.step("first"),
            setup.step("second", inputs={"terrain_run": {"step": "first"}}),
        ]
    )
    launch = InProcess(monkeypatch)
    run_chain(chain, launcher=launch)
    first_root = setup.runs_root("first")
    # A later run of the first step that failed is not the one the second step reads.
    run_under(monkeypatch, setup.config, setup.work_root("first"), setup.spec, "lit-first-r2")
    failed = first_root / "lit-first-r3"
    (failed / "phases").mkdir(parents=True)
    (failed / "run_manifest.json").write_text("{}", encoding="utf-8")

    summary = run_chain(chain, only=["second"], launcher=launch)

    assert summary["succeeded"] == 1
    written = json.loads(launch.commands[-1].spec.read_text(encoding="utf-8"))
    assert written["inputs"]["terrain_run"] == (first_root / "lit-first-r2").as_posix()
    assert launch.commands[-1].run_id == "lit-second-r2"
    # The step that was not chosen keeps the record of its earlier run.
    first = next(step for step in chain_status(chain)["steps"] if step["step"] == "first")
    assert (first["state"], first["run_id"]) == ("succeeded", "lit-first-r1")


def test_a_prerequisite_without_a_successful_run_skips_the_step(setup, monkeypatch):
    chain = setup.chain(
        [setup.step("first"), setup.step("second", inputs={"terrain_run": {"step": "first"}})]
    )

    summary = run_chain(chain, only=["second"], launcher=InProcess(monkeypatch))

    (step,) = summary["steps"]
    assert step["state"] == "skipped"
    assert step["reason"].startswith("prerequisite first has no successful run in")


def test_the_chain_waits_while_held_and_until_memory_is_free(setup, monkeypatch):
    chain = setup.chain([setup.step("first", min_free_memory_gb=8)])
    chain.hold_file.parent.mkdir(parents=True, exist_ok=True)
    chain.hold_file.touch()
    readings = iter([1 * GIB])
    sleeps: list[float] = []

    def sleep(seconds: float) -> None:
        sleeps.append(seconds)
        chain.hold_file.unlink()

    summary = run_chain(
        chain,
        launcher=InProcess(monkeypatch),
        available=lambda: next(readings, 64 * GIB),
        sleep=sleep,
        poll_seconds=7,
    )

    assert summary["succeeded"] == 1
    assert sleeps == [7]
    waiting = [line for line in _status_lines(chain) if "waiting:" in line]
    assert len(waiting) == 1
    assert (
        f"the hold file {chain.hold_file} exists; 1.00 GB available, 8.00 GB needed" in (waiting[0])
    )


def _finished_pid() -> int:
    process = subprocess.Popen([sys.executable, "-c", "pass"])
    process.wait()
    return process.pid


def _write_lock(runs_root: Path, run_id: str, pid: int) -> Path:
    runs_root.mkdir(parents=True, exist_ok=True)
    lock = runs_root / ".pipeline.lock"
    acquired = datetime.now(UTC).isoformat()
    lock.write_text(json.dumps({"run_id": run_id, "pid": pid, "acquired_at": acquired}))
    return lock


def test_a_stale_lock_fails_the_step_unless_clearing_is_asked_for(setup, monkeypatch):
    chain = setup.chain(
        [setup.step("first"), setup.step("second", inputs={"terrain_run": {"step": "first"}})]
    )
    lock = _write_lock(setup.runs_root("first"), "stopped-run", _finished_pid())

    summary = run_chain(chain, launcher=InProcess(monkeypatch), sleep=_never_wait)

    first, second = summary["steps"]
    assert first["state"] == "failed" and first["run_id"] is None
    assert "is stale: run stopped-run" in first["reason"]
    assert "--clear-stale-locks" in first["reason"] and "--remove-stale" in first["reason"]
    assert second["state"] == "skipped"
    assert lock.exists()

    summary = run_chain(chain, clear_stale_locks=True, launcher=InProcess(monkeypatch))

    assert summary["succeeded"] == 2
    assert not lock.exists()
    assert any(
        "removed the stale lock" in line and "stopped-run" in line for line in _status_lines(chain)
    )


def test_a_lock_held_by_a_running_process_is_waited_for(setup, monkeypatch):
    chain = setup.chain([setup.step("first")])
    lock = _write_lock(setup.runs_root("first"), "other-run", os.getpid())

    summary = run_chain(
        chain, launcher=InProcess(monkeypatch), sleep=lambda _seconds: lock.unlink()
    )

    assert summary["succeeded"] == 1
    assert any(
        "waiting: the runs root is locked: run other-run" in line and "is still running" in line
        for line in _status_lines(chain)
    )


def test_a_second_chain_process_is_refused(setup, monkeypatch):
    chain = setup.chain([setup.step("first")])
    chain.logs.mkdir(parents=True, exist_ok=True)
    lock = chain.logs / "test-chain.lock"
    lock.write_text(json.dumps({"pid": os.getpid(), "acquired_at": datetime.now(UTC).isoformat()}))

    with pytest.raises(ValueError, match="already runs in process"):
        run_chain(chain, launcher=InProcess(monkeypatch))

    lock.write_text(json.dumps({"pid": _finished_pid(), "acquired_at": "2026-11-04T00:00:00"}))
    assert run_chain(chain, launcher=InProcess(monkeypatch))["succeeded"] == 1
    assert "no longer runs; it was replaced" in _status_lines(chain)[0]
    assert not lock.exists()


def test_a_chain_lock_another_process_has_just_created_is_not_taken(setup, monkeypatch):
    """A chain starting while another has created its lock but not yet written its process into
    it leaves that lock alone; only once the grace period has passed is it taken for stale."""

    chain = setup.chain([setup.step("first")])
    chain.logs.mkdir(parents=True, exist_ok=True)
    lock = chain.logs / "test-chain.lock"
    lock.write_bytes(b"")

    with pytest.raises(ValueError, match="a process that has not yet written its lock"):
        run_chain(chain, launcher=InProcess(monkeypatch))
    assert lock.read_bytes() == b""

    old = datetime.now().timestamp() - 300
    os.utime(lock, (old, old))
    assert run_chain(chain, launcher=InProcess(monkeypatch))["succeeded"] == 1
    assert "named no process, which no longer runs; it was replaced" in _status_lines(chain)[0]
    assert not lock.exists()


def test_a_pinned_run_that_is_already_sealed_is_not_run_again(setup, monkeypatch):
    run_under(monkeypatch, setup.config, setup.work_root("first"), setup.spec, "pinned-r9")
    chain = setup.chain(
        [
            {
                **{k: v for k, v in setup.step("first").items() if k != "run_id_stem"},
                "run_id": "pinned-r9",
            },
            setup.step("second", inputs={"terrain_run": {"step": "first", "path": "phases/02"}}),
        ]
    )
    launch = InProcess(monkeypatch)

    summary = run_chain(chain, launcher=launch)

    assert [command.run_id for command in launch.commands] == ["lit-second-r1"]
    assert summary["steps"][0]["reason"] == "the pinned run was already sealed; not run again"
    written = json.loads(launch.commands[0].spec.read_text(encoding="utf-8"))
    expected = setup.runs_root("first") / "pinned-r9" / "phases" / "02"
    assert written["inputs"]["terrain_run"] == expected.as_posix()


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda steps: steps.reverse(), "needs first, which is no earlier step"),
        (lambda steps: steps.append(dict(steps[0])), "is used twice"),
        (lambda steps: steps[0].update(run_id="x-r1"), "either run_id_stem or a pinned run_id"),
        (lambda steps: steps[0].update(run_id_stem="bad/stem"), "safe portable path component"),
        (
            lambda steps: steps[1].update(
                inputs={"terrain_run": {"step": "first", "path": "../x"}}
            ),
            "must lie inside its run folder",
        ),
        (lambda steps: steps[0].update(name="3 d"), "name"),
        (lambda steps: steps[0].update(unknown=1), "unknown"),
    ],
)
def test_chain_files_are_checked(setup, change, message):
    steps = [setup.step("first"), setup.step("second", needs=["first"])]
    change(steps)
    with pytest.raises(ValueError, match=message):
        setup.chain(steps)


def test_snapshots_need_a_commit(setup):
    with pytest.raises(ValueError, match="name the commit to freeze"):
        setup.chain([setup.step("first")], code={"snapshots": "snapshots"})


def test_status_reports_a_chain_whose_process_is_gone(setup, monkeypatch):
    run_under(monkeypatch, setup.config, setup.work_root("first"), setup.spec, "lit-first-r1")
    chain = setup.chain([setup.step("first"), setup.step("second")])
    chain.logs.mkdir(parents=True, exist_ok=True)
    started = datetime.now(UTC).isoformat()
    record = {"run_id": "lit-first-r1", "runs_root": str(setup.runs_root("first"))}
    state = {
        "process": {"pid": _finished_pid(), "started_at": started},
        "started_at": started,
        "finished_at": None,
        "steps": {
            "first": {"state": "running", "started_at": started, **record},
            "second": {"state": "pending"},
        },
    }
    chain.state_path.write_text(json.dumps(state), encoding="utf-8")

    status = chain_status(chain)

    assert status["running"] is False
    first, second = status["steps"]
    assert (first["state"], first["run_outcome"]) == ("interrupted", "succeeded")
    assert second["state"] == "interrupted"


def _git(repository: Path, *arguments: str) -> str:
    identity = ["-c", "user.name=Pipeline Test", "-c", "user.email=pipeline@example.invalid"]
    completed = subprocess.run(
        ["git", "-C", str(repository), *identity, "-c", "commit.gpgsign=false", *arguments],
        capture_output=True,
        text=True,
        check=True,
    )
    return completed.stdout.strip()


def test_a_commit_is_frozen_once_and_checked_before_reuse(setup):
    repository = setup.work / "repository"
    package = repository / "src" / "mining_pipeline"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("VERSION = 1\n", encoding="utf-8")
    (repository / "config").mkdir()
    (repository / "config" / "area.json").write_text("{}\n", encoding="utf-8")
    _git(repository, "init", "-q")
    _git(repository, "add", ".")
    _git(repository, "commit", "-q", "-m", "First")
    sha = resolve_commit(repository, "HEAD")
    (package / "__init__.py").write_text("VERSION = 2\n", encoding="utf-8")
    snapshots = setup.work / "snapshots"
    snapshots.mkdir()

    target = freeze(repository, sha, snapshots)

    assert target == snapshots / f"code_{sha[:7]}"
    assert (target / "src" / "mining_pipeline" / "__init__.py").read_text() == "VERSION = 1\n"
    assert sorted(path.name for path in snapshots.iterdir()) == [target.name]
    (target / "src" / "mining_pipeline" / "__pycache__").mkdir()
    (target / "src" / "mining_pipeline" / "__pycache__" / "x.pyc").write_bytes(b"cache")
    assert freeze(repository, sha, snapshots) == target
    chain = setup.chain(
        [setup.step("first")],
        code={"repository": str(repository), "commit": "HEAD", "snapshots": str(snapshots)},
    )
    code = prepare_code(chain)
    assert (code.path, code.commit) == (target, sha)
    assert code.resolve(Path("config/area.json")) == target / "config" / "area.json"
    assert locate_code(chain) == target
    (target / "config" / "area.json").write_text('{"edited": true}\n', encoding="utf-8")
    with pytest.raises(ValueError, match=f"is not commit {sha}: 1 of its files differ"):
        freeze(repository, sha, snapshots)


def test_steps_run_as_processes_of_the_step_code(project):
    """End to end: real ``mining-pipeline run`` processes, through the command line."""

    config, _register, work = project
    spec = terrain_operation(work, config.target_epsg)
    broken = work / "broken-operation.json"
    broken.write_text(json.dumps({"source_spec": str(work / "missing-native.json")}))
    base = {
        "config": str(work / "config" / "areas" / "buduunkhad.json"),
        "workflow": "terrain.process",
        "work_root": str(work / "roots" / "terrain"),
    }
    document = {
        "name": "end-to-end",
        "code": {"repository": str(REPO_ROOT)},
        "steps": [
            {"name": "terrain", "spec": str(spec), "run_id_stem": "e2e-terrain", **base},
            {"name": "broken", "spec": str(broken), "run_id_stem": "e2e-broken", **base},
            {
                "name": "after",
                "spec": str(spec),
                "run_id_stem": "e2e-after",
                "needs": ["broken"],
                **base,
            },
        ],
    }
    path = work / "end-to-end.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    runner = CliRunner()

    planned = runner.invoke(app, ["chain", "run", str(path), "--dry-run"])
    assert planned.exit_code == 0, planned.output
    plan = json.loads(planned.stdout)
    assert [step["run_id"] for step in plan["steps"]] == [
        "e2e-terrain-r1",
        "e2e-broken-r1",
        "e2e-after-r1",
    ]
    runs_root = Path(plan["steps"][0]["runs_root"])
    assert runs_root.is_relative_to(work / "roots" / "terrain")

    result = runner.invoke(app, ["chain", "run", str(path)])

    assert result.exit_code == 1, result.output
    summary = json.loads(result.stdout)
    terrain, broken_step, after = summary["steps"]
    assert terrain["state"] == "succeeded", terrain
    assert (runs_root / "e2e-terrain-r1" / "phases" / "02").is_dir()
    if sys.platform == "win32":
        assert terrain["peak_memory_bytes"] > 10 * 1024**2
    assert broken_step["state"] == "failed"
    assert broken_step["reason"].startswith("exit code ")
    assert "missing-native.json" in broken_step["reason"]
    assert after["state"] == "skipped"
    logs = path.parent / "logs"
    assert (logs / "e2e-terrain-r1.out.txt").read_text(encoding="utf-8").strip()

    status = runner.invoke(app, ["chain", "status", str(path)])
    assert status.exit_code == 0, status.output
    assert [step["state"] for step in json.loads(status.stdout)["steps"]] == [
        "succeeded",
        "failed",
        "skipped",
    ]


def test_a_detached_chain_is_started_with_the_same_choices(setup, monkeypatch):
    from mining_pipeline.engine import processes

    chain = setup.chain([setup.step("first"), setup.step("3d", needs=["first"])])
    started: dict = {}

    def start(argv, **options):
        started.update(argv=list(argv), **options)
        return 4321

    monkeypatch.setattr(processes, "start_detached", start)

    result = CliRunner().invoke(
        app, ["chain", "run", str(chain.path), "--only", "3d", "--clear-stale-locks", "--detach"]
    )

    assert result.exit_code == 0, result.output
    report = json.loads(result.stdout)
    assert report["pid"] == 4321
    assert report["output"] == str(chain.logs / "test-chain.chain.out.txt")
    assert started["argv"][1:] == [
        "-m",
        "mining_pipeline.cli",
        "chain",
        "run",
        str(chain.path),
        "--only",
        "3d",
        "--clear-stale-locks",
    ]
    unknown = CliRunner().invoke(app, ["chain", "run", str(chain.path), "--only", "3", "--detach"])
    assert unknown.exit_code == 2
    assert "no step matches '3'" in unknown.output
