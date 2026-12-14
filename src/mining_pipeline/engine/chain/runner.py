"""Run a chain: its steps one at a time, each a ``mining-pipeline run`` of its own.

Each step runs as a separate process of the step code (``code.CodeFolder``) under its own work
root, through the run command and so the sealed run lifecycle. Before a step starts the chain
waits while the hold file exists, while less memory is available than the step needs, and while
another run holds the step's runs root; a lock left by a process that no longer runs fails the
step unless stale locks may be cleared. A step whose prerequisite did not succeed is skipped with
the reason. Every start, wait, exit and skip is a line of the status log, and the chain's state
(each step's run id, state, timing and peak memory) is rewritten after each change, so a chain
left overnight can be read at any time and needs nothing from the terminal that started it.
"""

from __future__ import annotations

import os
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, fields
from datetime import datetime
from pathlib import Path
from typing import Any, cast

from mining_pipeline.core.datasets.atomic import atomic_bytes
from mining_pipeline.core.datasets.fingerprints import sha256_file
from mining_pipeline.core.datasets.paths import beside, comparison_key
from mining_pipeline.core.resource_budget import admissible_memory_bytes
from mining_pipeline.engine import processes
from mining_pipeline.engine.chain.chain_file import (
    CHAIN_SPEC_SUFFIX,
    GIB,
    Chain,
    ChainStep,
    StepRun,
)
from mining_pipeline.engine.chain.code import CodeFolder, prepare_code
from mining_pipeline.engine.processes import Finished, keep_awake, process_running, run_tracked
from mining_pipeline.engine.storage.run_inventory import (
    MANIFEST_NAME,
    RunFolder,
    latest_successful_run,
    next_run_id,
    read_manifest,
    run_succeeded,
    succeeded,
)
from mining_pipeline.engine.storage.run_storage import (
    ExecutionLockError,
    ProcessLock,
    ProcessLockHeld,
    read_execution_lock,
    remove_stale_execution_lock,
    remove_stale_process_lock,
)
from mining_pipeline.strict_json import StrictJSONError, dump_json, load_json

#: How often a waiting or running step is checked.
POLL_SECONDS = 60.0
#: A wait whose reasons stay the same is noted again after this long.
_NOTE_EVERY_SECONDS = 30 * 60.0
#: States in which a step has not ended; with the chain process gone they are interrupted.
_OPEN_STATES = frozenset({"pending", "waiting", "running"})


@dataclass(frozen=True)
class StepCommand:
    """One step's run command, where its output goes and what it runs."""

    argv: tuple[str, ...]
    cwd: Path
    env: dict[str, str]
    stdout: Path
    stderr: Path
    config: Path
    workflow: str
    spec: Path
    run_id: str


#: Runs a step's command to its end; called with the command, the poll interval and a callback
#: taking the peak memory so far.
Launcher = Callable[[StepCommand, float, Callable[[int | None], None]], Finished]


def launch(
    command: StepCommand, poll_seconds: float, on_poll: Callable[[int | None], None]
) -> Finished:
    return run_tracked(
        command.argv,
        cwd=command.cwd,
        env=command.env,
        stdout=command.stdout,
        stderr=command.stderr,
        poll_seconds=poll_seconds,
        on_poll=on_poll,
    )


@dataclass
class StepRecord:
    """What the chain knows of a step's latest run."""

    state: str = "not run"
    run_id: str | None = None
    runs_root: str | None = None
    spec: str | None = None
    reason: str = ""
    started_at: str | None = None
    finished_at: str | None = None
    exit_code: int | None = None
    peak_memory_bytes: int | None = None

    @classmethod
    def from_dict(cls, value: object) -> StepRecord:
        known = {item.name for item in fields(cls)}
        data = cast(dict[str, Any], value) if isinstance(value, dict) else {}
        return cls(**{key: item for key, item in data.items() if key in known})


def _now() -> datetime:
    return datetime.now().astimezone()


def _gb(value: int | None) -> str:
    return "unknown" if value is None else f"{value / GIB:.2f} GB"


def _minutes(started: str | None, finished: str | None) -> float | None:
    if not started:
        return None
    end = datetime.fromisoformat(finished) if finished else _now()
    return round((end - datetime.fromisoformat(started)).total_seconds() / 60.0, 1)


def _rebound(value: object, folders: Sequence[tuple[str, int, str]]) -> object:
    """``value`` with every path inside one of ``folders`` (its comparison key, the number of
    parts of that key and the folder read in its place) moved into the folder read instead."""

    if isinstance(value, dict):
        return {key: _rebound(item, folders) for key, item in value.items()}
    if isinstance(value, list):
        return [_rebound(item, folders) for item in value]
    if not isinstance(value, str) or (key := comparison_key(value)) is None:
        return value
    for old, depth, new in folders:
        if key == old or key.startswith(old + os.sep):
            rest = Path(os.path.normpath(value)).parts[depth:]
            return "/".join((new, *rest))
    return value


def _write_record(target: Path, document: object) -> Path:
    data = dump_json(document).encode("utf-8")
    if target.exists():
        if target.read_bytes() != data:
            raise ValueError(f"{target} exists with other inputs; it is the record of another run")
        return target
    atomic_bytes(target, data)
    return target


def materialise(
    spec: Path, inputs: dict[str, object], run_id: str, rebind: dict[str, Path] | None = None
) -> Path:
    """Write the invocation ``spec`` with ``inputs`` replaced beside it, for run ``run_id``.

    It is written beside the specification because the paths an invocation names, its native
    specification's and some parameters', resolve against the specification's own folder. Each
    run folder ``rebind`` names is read in the run given in its place, in the invocation and in
    its native specification; a native specification that changes is written beside its own
    file in the same way, for the same reason.
    """

    document = load_json(spec, label="invocation")
    if not isinstance(document, dict):
        raise ValueError(f"invocation {spec} is not a JSON object")
    invocation = cast(dict[str, Any], document)
    current = invocation.get("inputs") or {}
    if not isinstance(current, dict):
        raise ValueError(f"the inputs of invocation {spec} are not a JSON object")
    invocation["inputs"] = {**current, **inputs}
    folders = [
        (key, len(Path(key).parts), new.as_posix())
        for old, new in (rebind or {}).items()
        if (key := comparison_key(old)) is not None
    ]
    if folders:
        invocation = cast(dict[str, Any], _rebound(invocation, folders))
        native = invocation.get("source_spec")
        if isinstance(native, str):
            native_path = beside(native, spec.parent)
            original = load_json(native_path, label="native specification")
            changed = _rebound(original, folders)
            if changed != original:
                record = native_path.with_name(f"{native_path.stem}.{run_id}{CHAIN_SPEC_SUFFIX}")
                invocation["source_spec"] = _write_record(record, changed).as_posix()
    return _write_record(spec.with_name(f"{spec.stem}.{run_id}{CHAIN_SPEC_SUFFIX}"), invocation)


class _ChainLock:
    """One process at a time runs a chain: its lock (``run_storage.ProcessLock``) names the
    process. A lock whose process has ended is replaced; one just created and not yet written is
    the other process's for the lock's grace period."""

    def __init__(self, chain: Chain) -> None:
        self.path = chain.logs / f"{chain.name}.lock"
        self.chain = chain.name
        self.replaced = ""
        self._lock = ProcessLock(self.path)

    def __enter__(self) -> _ChainLock:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        for _attempt in range(2):
            try:
                self._lock.__enter__()
            except ProcessLockHeld as held:
                record = held.record
                if record is None:
                    continue
                if record.running:
                    owner = (
                        f"process {record.pid}"
                        if record.pid is not None
                        else "a process that has not yet written its lock"
                    )
                    raise ValueError(
                        f"chain {self.chain} already runs in {owner}; its lock is {self.path}"
                    ) from None
                try:
                    remove_stale_process_lock(self.path)
                except ExecutionLockError as exc:
                    raise ValueError(f"chain {self.chain} cannot take its lock: {exc}") from None
                owner = f"process {record.pid}" if record.pid is not None else "no process"
                self.replaced = (
                    f"the chain's lock {self.path} named {owner}, which no longer runs; it was "
                    "replaced"
                )
                continue
            return self
        raise ValueError(f"cannot take the chain's lock {self.path}")

    def __exit__(self, *exc: object) -> None:
        self._lock.__exit__(None, None, None)


def _mapping(value: object) -> dict[str, Any]:
    return cast(dict[str, Any], value) if isinstance(value, dict) else {}


def _load_state(chain: Chain) -> dict[str, Any]:
    try:
        data = load_json(chain.state_path, label="chain state")
    except StrictJSONError:
        return {}
    return cast(dict[str, Any], data) if isinstance(data, dict) else {}


class _Runner:
    def __init__(
        self,
        chain: Chain,
        code: CodeFolder,
        roots: dict[str, Path],
        selected: Sequence[ChainStep],
        *,
        clear_stale_locks: bool,
        launcher: Launcher,
        available: Callable[[], int],
        sleep: Callable[[float], None],
        poll_seconds: float,
        echo: Callable[[str], None] | None,
    ) -> None:
        self.chain, self.code, self.roots = chain, code, roots
        self.selected = {step.name for step in selected}
        self.clear_stale_locks, self.launcher = clear_stale_locks, launcher
        self.available, self.sleep, self.poll_seconds, self.echo = (
            available,
            sleep,
            poll_seconds,
            echo,
        )
        previous = _mapping(_load_state(chain).get("steps"))
        self.records = {
            step.name: StepRecord(state="pending")
            if step.name in self.selected
            else StepRecord.from_dict(previous.get(step.name))
            for step in chain.steps
        }
        self.state: dict[str, Any] = {
            "chain": chain.name,
            "chain_file": str(chain.path),
            # The chain file's bytes as it ran, which recording its runs checks (`update_record`).
            "chain_sha256": sha256_file(chain.path),
            "process": {"pid": os.getpid(), "started_at": _now().isoformat()},
            "code": {"folder": str(code.path), "commit": code.commit},
            "started_at": _now().isoformat(),
            "finished_at": None,
            "error": "",
            "selected": [step.name for step in selected],
        }

    # ---- records ----------------------------------------------------------- #

    def save(self) -> None:
        state = {**self.state, "steps": {name: asdict(item) for name, item in self.records.items()}}
        atomic_bytes(self.chain.state_path, dump_json(state).encode("utf-8"))

    def note(self, label: str, text: str) -> None:
        line = f"{datetime.now().strftime('%Y-%m-%dT%H:%M:%S')} {label}: {text}"
        self.chain.status_log.parent.mkdir(parents=True, exist_ok=True)
        with self.chain.status_log.open("a", encoding="utf-8") as stream:
            stream.write(line + "\n")
        if self.echo is not None:
            self.echo(line)

    def label(self, step: ChainStep) -> str:
        run_id = self.records[step.name].run_id
        base = f"{self.chain.name}/{step.name}"
        return f"{base} {run_id}" if run_id else base

    def finish(self, step: ChainStep, state: str, reason: str = "") -> None:
        record = self.records[step.name]
        record.state, record.reason, record.finished_at = state, reason, _now().isoformat()
        self.save()

    # ---- prerequisites and references ---------------------------------------- #

    def run_of(self, name: str) -> RunFolder | None:
        """The run a step stands for: this chain's run of it when the step was chosen, else its
        latest successful run."""

        root = self.roots[name]
        if name in self.selected:
            record = self.records[name]
            if record.state == "succeeded" and record.run_id:
                return RunFolder(root, record.run_id)
            return None
        step = self.chain.step(name)
        if step.run_id is not None:
            return RunFolder(root, step.run_id) if run_succeeded(root, step.run_id) else None
        run_id = latest_successful_run(root, cast(str, step.run_id_stem))
        return RunFolder(root, run_id) if run_id else None

    def blocker(self, step: ChainStep) -> str:
        for name in step.prerequisites():
            if name in self.selected:
                record = self.records[name]
                if record.state != "succeeded":
                    run = f" ({record.run_id})" if record.run_id else ""
                    return f"prerequisite {name}{run} {record.state}"
            elif self.run_of(name) is None:
                return f"prerequisite {name} has no successful run in {self.roots[name]}"
        return ""

    def inputs(self, step: ChainStep) -> dict[str, object]:
        def value(item: object) -> object:
            if not isinstance(item, StepRun):
                return item
            run = cast(RunFolder, self.run_of(item.step))
            return (run.path / item.path if item.path else run.path).as_posix()

        return {
            key: [value(item) for item in given] if isinstance(given, list) else value(given)
            for key, given in step.inputs.items()
        }

    def rebind(self, step: ChainStep) -> dict[str, Path]:
        return {
            folder: cast(RunFolder, self.run_of(run.step)).path
            if isinstance(run, StepRun)
            else Path(run)
            for folder, run in step.rebind.items()
        }

    # ---- waiting ------------------------------------------------------------- #

    def wait(self, step: ChainStep, root: Path) -> str:
        """Wait until the step may start; the reason it cannot, or "" once it may."""

        need = self.chain.min_free_bytes(step)
        last_reasons: tuple[str, ...] = ()
        last_note = 0.0
        while True:
            reasons: dict[str, str] = {}
            if self.chain.hold_file.exists():
                reasons["hold"] = f"the hold file {self.chain.hold_file} exists"
            available = self.available()
            if available < need:
                reasons["memory"] = f"{_gb(available)} available, {_gb(need)} needed"
            lock = read_execution_lock(root)
            if lock is not None and not lock.running:
                if not self.clear_stale_locks:
                    return (
                        f"the runs root's lock {lock.path} is stale: {lock.describe()}. Run the "
                        "chain with --clear-stale-locks, or remove it with: mining-pipeline runs "
                        f'locks "{root}" --remove-stale'
                    )
                removed = remove_stale_execution_lock(root)
                if removed is not None:
                    self.note(
                        self.label(step),
                        f"removed the stale lock {removed.path}: {removed.describe()}",
                    )
                continue
            if lock is not None:
                reasons["lock"] = f"the runs root is locked: {lock.describe()}"
            if not reasons:
                return ""
            record = self.records[step.name]
            if record.state != "waiting":
                record.state = "waiting"
                self.save()
            if (
                tuple(reasons) != last_reasons
                or time.monotonic() - last_note >= _NOTE_EVERY_SECONDS
            ):
                self.note(self.label(step), "waiting: " + "; ".join(reasons.values()))
                last_reasons, last_note = tuple(reasons), time.monotonic()
            self.sleep(self.poll_seconds)

    # ---- one step -------------------------------------------------------------- #

    def command(self, step: ChainStep, run_id: str, spec: Path) -> StepCommand:
        config = self.code.resolve(step.config)
        logs = self.chain.logs
        return StepCommand(
            argv=(
                sys.executable,
                "-m",
                "mining_pipeline.cli",
                "run",
                "--config",
                str(config),
                "--workflow",
                step.workflow,
                "--spec",
                str(spec),
                "--run-id",
                run_id,
            ),
            cwd=self.code.path,
            env=self.code.environment(self.chain.work_root(step)),
            stdout=logs / f"{run_id}.out.txt",
            stderr=logs / f"{run_id}.err.txt",
            config=config,
            workflow=step.workflow,
            spec=spec,
            run_id=run_id,
        )

    def sample(self, command: StepCommand, peak: int | None) -> None:
        line = (
            f"{datetime.now().strftime('%Y-%m-%dT%H:%M:%S')} peak {_gb(peak)}, "
            f"{_gb(self.available())} available\n"
        )
        with (self.chain.logs / f"{command.run_id}.memory.txt").open("a", encoding="utf-8") as out:
            out.write(line)

    def outcome(self, root: Path, command: StepCommand, finished: Finished) -> tuple[str, str]:
        folder = RunFolder(root, command.run_id)
        manifest = read_manifest(folder) if (folder.path / MANIFEST_NAME).is_file() else None
        if finished.exit_code == 0 and manifest is not None and succeeded(manifest):
            return "succeeded", ""
        if manifest is not None and (manifest.error or not manifest.finished_at):
            detail = manifest.error or "the run did not finish"
        elif finished.exit_code == 0:
            detail = f"no successful run manifest at {folder.path}"
        else:
            detail = _last_line(command.stderr) or f"see {command.stderr}"
        return "failed", f"exit code {finished.exit_code}: {detail}"

    def step(self, step: ChainStep) -> None:
        record, root = self.records[step.name], self.roots[step.name]
        blocker = self.blocker(step)
        if blocker:
            self.finish(step, "skipped", blocker)
            self.note(self.label(step), f"skipped, {blocker}")
            return
        if step.run_id is not None and (root / step.run_id).exists():
            record.run_id, record.runs_root = step.run_id, str(root)
            if run_succeeded(root, step.run_id):
                self.finish(step, "succeeded", "the pinned run was already sealed; not run again")
            else:
                self.finish(step, "failed", f"the pinned run {step.run_id} exists unsuccessful")
            self.note(self.label(step), record.reason)
            return
        failure = self.wait(step, root)
        if failure:
            self.finish(step, "failed", failure)
            self.note(self.label(step), f"not started: {failure}")
            return
        try:
            run_id = step.run_id or next_run_id(root, cast(str, step.run_id_stem))
            spec = self.code.resolve(step.spec)
            if step.inputs or step.rebind:
                spec = materialise(spec, self.inputs(step), run_id, self.rebind(step))
            command = self.command(step, run_id, spec)
        except (OSError, ValueError) as exc:
            self.finish(step, "failed", f"{type(exc).__name__}: {exc}")
            self.note(self.label(step), f"not started: {record.reason}")
            return
        record.run_id, record.runs_root, record.spec = run_id, str(root), str(spec)
        record.state, record.started_at = "running", _now().isoformat()
        record.exit_code = record.peak_memory_bytes = record.finished_at = None
        record.reason = ""
        self.save()
        self.note(
            self.label(step),
            f"started with {_gb(self.available())} available, work root "
            f"{self.chain.work_root(step)}, invocation {spec}",
        )
        try:
            finished = self.launcher(
                command, self.poll_seconds, lambda peak: self.sample(command, peak)
            )
        except OSError as exc:
            self.finish(step, "failed", f"the run could not be started: {exc}")
            self.note(self.label(step), record.reason)
            return
        state, reason = self.outcome(root, command, finished)
        record.exit_code, record.peak_memory_bytes = finished.exit_code, finished.peak_memory_bytes
        self.finish(step, state, reason)
        minutes = _minutes(record.started_at, record.finished_at)
        text = (
            f"exited with code {finished.exit_code} after {minutes} min; peak memory "
            f"{_gb(finished.peak_memory_bytes)}; {state}"
        )
        self.note(self.label(step), f"{text}: {reason}" if reason else text)

    def run(self, selected: Sequence[ChainStep], replaced_lock: str) -> dict[str, Any]:
        commit = f" (commit {self.code.commit})" if self.code.commit else ""
        self.save()
        if replaced_lock:
            self.note(self.chain.name, replaced_lock)
        self.note(
            self.chain.name,
            f"started in process {os.getpid()} on the code in {self.code.path}{commit}; steps "
            + ", ".join(step.name for step in selected),
        )
        try:
            with keep_awake():
                for step in selected:
                    self.step(step)
        except BaseException as exc:
            self.state["error"] = f"{type(exc).__name__}: {exc}"
            self.state["finished_at"] = _now().isoformat()
            for record in self.records.values():
                if record.state in _OPEN_STATES:
                    record.state, record.reason = "interrupted", self.state["error"]
            self.save()
            self.note(self.chain.name, f"FAILED: {self.state['error']}")
            raise
        self.state["finished_at"] = _now().isoformat()
        self.save()
        chosen = [self.records[step.name] for step in selected]
        counts = {
            state: sum(record.state == state for record in chosen)
            for state in ("succeeded", "failed", "skipped")
        }
        self.note(
            self.chain.name,
            f"done: {counts['succeeded']} succeeded, {counts['failed']} failed, "
            f"{counts['skipped']} skipped",
        )
        return {
            "chain": self.chain.name,
            "status_log": str(self.chain.status_log),
            "state": str(self.chain.state_path),
            **counts,
            "steps": [{"step": step.name, **asdict(self.records[step.name])} for step in selected],
        }


def _last_line(path: Path) -> str:
    try:
        with path.open("rb") as stream:
            stream.seek(0, os.SEEK_END)
            stream.seek(max(0, stream.tell() - 4096))
            tail = stream.read().decode("utf-8", errors="replace")
    except OSError:
        return ""
    lines = [line.strip() for line in tail.splitlines() if line.strip()]
    return lines[-1][:400] if lines else ""


def _step_roots(chain: Chain, code: CodeFolder) -> dict[str, Path]:
    places = [(code.resolve(step.config), chain.work_root(step)) for step in chain.steps]
    return dict(zip((step.name for step in chain.steps), code.runs_roots(places), strict=True))


def run_chain(
    chain: Chain,
    *,
    only: Sequence[str] = (),
    start: str | None = None,
    clear_stale_locks: bool = False,
    launcher: Launcher = launch,
    available: Callable[[], int] = admissible_memory_bytes,
    sleep: Callable[[float], None] = time.sleep,
    poll_seconds: float = POLL_SECONDS,
    echo: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Run the chosen steps of ``chain`` one at a time; return each step's outcome.

    Steps not chosen keep their earlier record, and a chosen step that refers to one reads that
    step's latest successful run.
    """

    selected = chain.select(only, start)
    chain.logs.mkdir(parents=True, exist_ok=True)
    with _ChainLock(chain) as lock:
        code = prepare_code(chain)
        runner = _Runner(
            chain,
            code,
            _step_roots(chain, code),
            selected,
            clear_stale_locks=clear_stale_locks,
            launcher=launcher,
            available=available,
            sleep=sleep,
            poll_seconds=poll_seconds,
            echo=echo,
        )
        return runner.run(selected, lock.replaced)


def start_chain(
    chain: Chain,
    *,
    only: Sequence[str] = (),
    start: str | None = None,
    clear_stale_locks: bool = False,
) -> dict[str, Any]:
    """Start ``chain`` in a hidden process that outlives the caller; return where to follow it."""

    argv = [sys.executable, "-m", "mining_pipeline.cli", "chain", "run", str(chain.path)]
    argv += [part for value in only for part in ("--only", value)]
    argv += ["--from", start] if start else []
    argv += ["--clear-stale-locks"] if clear_stale_locks else []
    output = chain.logs / f"{chain.name}.chain.out.txt"
    pid = processes.start_detached(argv, cwd=Path.cwd(), env=dict(os.environ), output=output)
    return {
        "chain": chain.name,
        "pid": pid,
        "status_log": str(chain.status_log),
        "state": str(chain.state_path),
        "output": str(output),
    }


def plan_chain(
    chain: Chain, *, only: Sequence[str] = (), start: str | None = None
) -> dict[str, Any]:
    """What ``run_chain`` would run now: each chosen step's runs root, next run id, the runs its
    prerequisites stand for and the lock of its runs root. Nothing is run."""

    selected = chain.select(only, start)
    code = prepare_code(chain)
    roots = _step_roots(chain, code)
    chosen = {step.name for step in selected}
    planned: dict[str, str] = {}
    steps = []
    for step in selected:
        root = roots[step.name]
        stem = cast(str, step.run_id_stem) if step.run_id is None else ""
        taken = [run_id for name, run_id in planned.items() if roots[name] == root]
        run_id = step.run_id or _next_after(root, stem, taken)
        planned[step.name] = run_id
        prerequisites = {}
        for name in step.prerequisites():
            if name in chosen:
                prerequisites[name] = f"{planned[name]} (this chain run)"
            else:
                step_of = chain.step(name)
                found = (
                    step_of.run_id
                    if step_of.run_id and run_succeeded(roots[name], step_of.run_id)
                    else latest_successful_run(roots[name], step_of.run_id_stem or "")
                )
                prerequisites[name] = found or "no successful run: the step would be skipped"
        lock = read_execution_lock(root)
        steps.append(
            {
                "step": step.name,
                "workflow": step.workflow,
                "config": str(code.resolve(step.config)),
                "spec": str(code.resolve(step.spec)),
                "work_root": str(chain.work_root(step)),
                "runs_root": str(root),
                "run_id": run_id,
                "prerequisites": prerequisites,
                "min_free_memory_gb": chain.min_free_bytes(step) / GIB,
                "lock": lock.describe() if lock is not None else None,
            }
        )
    return {
        "chain": chain.name,
        "code": {"folder": str(code.path), "commit": code.commit},
        "hold_file": str(chain.hold_file),
        "status_log": str(chain.status_log),
        "steps": steps,
    }


def _next_after(root: Path, stem: str, planned: list[str]) -> str:
    """The next free run id once the runs planned before it in the same runs root exist."""

    run_id = next_run_id(root, stem)
    while run_id in planned:
        number = int(run_id.rsplit("-r", 1)[1]) + 1
        run_id = f"{stem}-r{number}"
    return run_id


def chain_status(chain: Chain) -> dict[str, Any]:
    """Each step's latest run as the chain recorded it, and whether the chain still runs."""

    state = _load_state(chain)
    process = _mapping(state.get("process"))
    pid, since = process.get("pid"), process.get("started_at")
    running = (
        not state.get("finished_at")
        and isinstance(pid, int)
        and process_running(
            pid, owner_since=datetime.fromisoformat(since) if isinstance(since, str) else None
        )
    )
    recorded = _mapping(state.get("steps"))
    steps = []
    for step in chain.steps:
        record = StepRecord.from_dict(recorded.get(step.name))
        entry: dict[str, Any] = {"step": step.name, **asdict(record)}
        if record.state in _OPEN_STATES and not running and state:
            entry["state"] = "interrupted"
            if record.run_id and record.runs_root:
                manifest = read_manifest(RunFolder(Path(record.runs_root), record.run_id))
                entry["run_outcome"] = (
                    "no manifest"
                    if manifest is None
                    else "succeeded"
                    if succeeded(manifest)
                    else "failed"
                    if manifest.finished_at
                    else "unfinished"
                )
        entry["minutes"] = _minutes(record.started_at, record.finished_at)
        entry["peak_memory_gb"] = (
            None if record.peak_memory_bytes is None else round(record.peak_memory_bytes / GIB, 2)
        )
        steps.append(entry)
    return {
        "chain": chain.name,
        "running": bool(running),
        "process": process or None,
        "started_at": state.get("started_at"),
        "finished_at": state.get("finished_at"),
        "error": state.get("error") or "",
        "code": state.get("code"),
        "status_log": str(chain.status_log),
        "hold_file": str(chain.hold_file),
        "held": chain.hold_file.exists(),
        "steps": steps,
    }
