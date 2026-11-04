"""A lock left by a stopped run is recognised as stale, reported plainly and removed only on request."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from typer.testing import CliRunner

from mining_pipeline.cli import app
from mining_pipeline.engine.processes import process_running, run_tracked, start_detached
from mining_pipeline.engine.storage.run_storage import (
    ExecutionLockError,
    ProjectExecutionLock,
    read_execution_lock,
    remove_stale_execution_lock,
)


def _finished_pid() -> int:
    process = subprocess.Popen([sys.executable, "-c", "pass"])
    process.wait()
    return process.pid


def _lock(runs_root: Path, pid: int, *, acquired: datetime | None = None) -> Path:
    runs_root.mkdir(parents=True, exist_ok=True)
    path = runs_root / ".pipeline.lock"
    taken = (acquired or datetime.now(UTC)).isoformat()
    path.write_text(json.dumps({"run_id": "stopped-run", "pid": pid, "acquired_at": taken}))
    return path


def _running(runs_root: Path) -> bool:
    record = read_execution_lock(runs_root)
    assert record is not None
    return record.running


def test_a_process_is_running_only_while_it_runs():
    assert process_running(os.getpid())
    assert not process_running(_finished_pid())
    assert not process_running(0)


@pytest.mark.skipif(sys.platform != "win32", reason="process creation times are read on Windows")
def test_a_reused_process_id_does_not_own_an_older_lock():
    # This process was created after 2001, so it cannot be the one that took a lock then.
    assert not process_running(os.getpid(), owner_since=datetime(2001, 1, 1, tzinfo=UTC))
    assert process_running(os.getpid(), owner_since=datetime.now(UTC))


def test_a_tracked_command_reports_its_exit_code_and_peak_memory(tmp_path):
    allocate = "import sys; block = b'x' * (200 * 1024 * 1024); sys.exit(3)"
    samples: list[int | None] = []

    finished = run_tracked(
        [sys.executable, "-c", allocate],
        cwd=tmp_path,
        env=dict(os.environ),
        stdout=tmp_path / "out.txt",
        stderr=tmp_path / "err.txt",
        poll_seconds=0.05,
        on_poll=samples.append,
    )

    assert finished.exit_code == 3
    assert finished.peak_memory_bytes is not None
    assert finished.peak_memory_bytes >= 200 * 1024 * 1024


def test_a_stale_lock_is_reported_and_removed_only_on_request(tmp_path):
    runs_root = tmp_path / "runs"
    path = _lock(runs_root, _finished_pid())

    record = read_execution_lock(runs_root)
    assert record is not None and not record.running
    assert record.run_id == "stopped-run"
    assert "is no longer running, so the lock is stale" in record.describe()
    with pytest.raises(ExecutionLockError, match="left behind") as caught:
        ProjectExecutionLock(runs_root, "next-run").__enter__()
    assert f'mining-pipeline runs locks "{runs_root.absolute()}" --remove-stale' in str(
        caught.value
    )
    assert path.exists()

    assert remove_stale_execution_lock(runs_root) == record
    assert not path.exists()
    assert remove_stale_execution_lock(runs_root) is None
    with ProjectExecutionLock(runs_root, "next-run"):
        assert _running(runs_root)


def test_a_held_lock_is_never_removed(tmp_path):
    runs_root = tmp_path / "runs"
    path = _lock(runs_root, os.getpid())

    with pytest.raises(ExecutionLockError, match="is held: run stopped-run"):
        remove_stale_execution_lock(runs_root)
    assert path.exists()


def test_a_lock_that_names_no_process_is_stale_only_once_old(tmp_path):
    runs_root = tmp_path / "runs"
    runs_root.mkdir()
    path = runs_root / ".pipeline.lock"
    path.write_bytes(b"")

    assert _running(runs_root)
    old = (datetime.now() - timedelta(minutes=5)).timestamp()
    os.utime(path, (old, old))
    assert not _running(runs_root)


def test_the_locks_command_lists_locks_and_removes_the_stale_ones(tmp_path):
    work_root = tmp_path / "work"
    stale = _lock(work_root / "licence" / "work" / "runs", _finished_pid())
    held = _lock(work_root / "licence" / "area" / "work" / "runs", os.getpid())
    runner = CliRunner()

    listed = runner.invoke(app, ["runs", "locks", str(work_root)])

    assert listed.exit_code == 0, listed.output
    states = {item["lock"]: item["state"] for item in json.loads(listed.stdout)["locks"]}
    assert states == {str(stale): "stale", str(held): "running"}
    assert stale.exists()

    removed = runner.invoke(app, ["runs", "locks", str(work_root), "--remove-stale"])

    assert removed.exit_code == 0, removed.output
    report = {item["lock"]: item["removed"] for item in json.loads(removed.stdout)["locks"]}
    assert report == {str(stale): True, str(held): False}
    assert not stale.exists() and held.exists()


def test_a_detached_command_runs_on_its_own(tmp_path):
    marker = tmp_path / "marker.txt"
    script = f"import pathlib; pathlib.Path({str(marker)!r}).write_text('ran')"

    pid = start_detached(
        [sys.executable, "-c", script],
        cwd=tmp_path,
        env=dict(os.environ),
        output=tmp_path / "o.txt",
    )

    assert pid > 0
    deadline = time.monotonic() + 60
    while not marker.exists() and time.monotonic() < deadline:
        time.sleep(0.1)
    assert marker.read_text() == "ran"
