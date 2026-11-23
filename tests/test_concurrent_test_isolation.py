from __future__ import annotations

import os
import stat
import subprocess
import sys
import time
from pathlib import Path


def _wait_for(path: Path, *, timeout_seconds: float = 20.0) -> None:
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        if path.exists():
            return
        time.sleep(0.05)
    raise AssertionError(f"timed out waiting for {path.name}")


def _signal(path: Path, text: str) -> None:
    # The other process waits for the file to exist and then reads it, so it must never see the
    # file before its text is in it: write it beside the target and rename it into place.
    staged = path.with_name(path.name + ".partial")
    staged.write_text(text, encoding="utf-8")
    os.replace(staged, path)


def test_two_concurrent_pytest_sessions_keep_owned_temporary_roots(
    project,
    tmp_path: Path,
) -> None:
    probe_id = os.environ.get("MINING_PIPELINE_CONCURRENT_PROBE_ID")
    coordination_value = os.environ.get("MINING_PIPELINE_CONCURRENT_PROBE_DIR")
    if probe_id is not None and coordination_value is not None:
        _config, _register, work = project
        coordination = Path(coordination_value)
        owner = work / f"owner-{probe_id}.txt"
        owner.write_text(probe_id, encoding="utf-8")
        _signal(coordination / f"ready-{probe_id}", str(work))
        _wait_for(coordination / "ready-a")
        _wait_for(coordination / "ready-b")
        assert owner.read_text(encoding="utf-8") == probe_id
        if probe_id == "b":
            return
        _wait_for(coordination / "b-terminated")
        assert owner.read_text(encoding="utf-8") == "a"
        owner.write_text("a-after-b-teardown", encoding="utf-8")
        assert owner.read_text(encoding="utf-8") == "a-after-b-teardown"
        _signal(coordination / "a-survived", str(owner))
        _wait_for(coordination / "release-a")
        return

    repository = Path(__file__).resolve().parents[1]
    test_file = Path(__file__).resolve()
    probe_test = "test_two_concurrent_pytest_sessions_keep_owned_temporary_roots"
    coordination = tmp_path / "coordination"
    coordination.mkdir()
    base_env = os.environ.copy()
    base_env["MINING_PIPELINE_CONCURRENT_PROBE_DIR"] = str(coordination)
    base_env["PYTHONPATH"] = str(repository / "src")

    def start(probe: str) -> subprocess.Popen[str]:
        env = base_env | {"MINING_PIPELINE_CONCURRENT_PROBE_ID": probe}
        return subprocess.Popen(
            [sys.executable, "-m", "pytest", "-q", f"{test_file}::{probe_test}"],
            cwd=repository,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )

    first = start("a")
    _wait_for(coordination / "ready-a")
    second = start("b")
    _wait_for(coordination / "ready-b")
    second_stdout, second_stderr = second.communicate(timeout=30)
    assert second.returncode == 0, second_stdout + second_stderr
    _signal(coordination / "b-terminated", "reaped")
    _wait_for(coordination / "a-survived")
    owner = Path((coordination / "a-survived").read_text(encoding="utf-8"))
    assert owner.read_text(encoding="utf-8") == "a-after-b-teardown"
    _signal(coordination / "release-a", "release")
    first_stdout, first_stderr = first.communicate(timeout=30)
    assert first.returncode == 0, first_stdout + first_stderr


def test_a_new_session_removes_only_the_roots_of_ended_sessions(tmp_path: Path) -> None:
    from tests import conftest

    ended = subprocess.run(
        [sys.executable, "-c", "import os; print(os.getpid())"],
        check=True,
        capture_output=True,
        text=True,
    )
    ended_pid = int(ended.stdout)
    running = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        roots = {
            "ended basetemp": tmp_path / f"pt{ended_pid:x}",
            "ended short root": tmp_path / f"s{ended_pid:x}",
            "running basetemp": tmp_path / f"pt{running.pid:x}",
            "this session": tmp_path / f"pt{os.getpid():x}",
            "not a session root": tmp_path / "keep-me",
        }
        for root in roots.values():
            (root / "popen-gw0").mkdir(parents=True)
            # The tests seal runs, whose files are read-only; an ended session's go with it.
            sealed = root / "popen-gw0" / "sealed.json"
            sealed.write_text("{}", encoding="utf-8")
            sealed.chmod(stat.S_IREAD)
        removed = conftest._prune_finished_sessions(tmp_path)
    finally:
        running.kill()
        running.wait()

    assert sorted(removed) == sorted([roots["ended basetemp"], roots["ended short root"]])
    assert not roots["ended basetemp"].exists() and not roots["ended short root"].exists()
    for name in ("running basetemp", "this session", "not a session root"):
        assert roots[name].is_dir(), name
