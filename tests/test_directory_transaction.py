"""Replacement failures preserve both the original data and interrupted writes."""

import json
import os
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from mining_pipeline.core.datasets import directory_transaction as transaction


def _directories(tmp_path):
    destination, staging = tmp_path / "delivery", tmp_path / "staging"
    destination.mkdir()
    staging.mkdir()
    for name in ("a", "b", "c"):
        (destination / name).write_text(f"old {name}")
        (staging / name).write_text(f"new {name}")
    return destination, staging


@pytest.mark.parametrize("contents_only", [True, False])
def test_post_install_validation_failure_restores_originals(tmp_path, contents_only):
    destination, staging = _directories(tmp_path)

    def verify(path):
        assert (path / "a").read_text() == "new a"
        if path == destination:
            (path / "application-write").write_text("retain this")
            raise ValueError("post-install validation failed")

    with pytest.raises(ValueError, match="post-install"):
        transaction.install_directory(staging, destination, verify, contents_only=contents_only)
    for name in ("a", "b", "c"):
        assert (destination / name).read_text() == f"old {name}"
    # Writes by a reader are retained either beside the originals or in the interrupted copy.
    assert any(p.read_text() == "retain this" for p in tmp_path.rglob("application-write"))
    assert not transaction._journal_path(destination).exists()


@pytest.mark.parametrize("interruption", [1, 2, 3])
def test_recovery_can_itself_be_interrupted_and_retried(tmp_path, monkeypatch, interruption):
    destination, staging = _directories(tmp_path)
    original = Path.rename
    moves = 0

    def interrupted_restore(path, target):
        nonlocal moves
        result = original(path, target)
        if path.parent.name.startswith(".tx-backup-"):
            moves += 1
            if moves == interruption:
                raise OSError("interrupted after restoring an original")
        return result

    def verify(path):
        if path == destination:
            raise ValueError("invalid replacement")

    monkeypatch.setattr(Path, "rename", interrupted_restore)
    with pytest.raises(transaction.DirectoryTransactionError, match="recoverable"):
        transaction.install_directory(staging, destination, verify, contents_only=True)
    monkeypatch.setattr(Path, "rename", original)
    transaction.recover_directory(destination)
    transaction.recover_directory(destination)
    assert {p.name: p.read_text() for p in destination.iterdir()} == {
        name: f"old {name}" for name in ("a", "b", "c")
    }


def test_a_second_writer_cannot_replace_a_locked_destination(tmp_path):
    destination, staging = _directories(tmp_path)
    with (
        transaction.destination_lock(destination),
        pytest.raises(transaction.DirectoryTransactionError, match="another writer"),
    ):
        transaction.install_directory(staging, destination, lambda path: None)
    assert (destination / "a").read_text() == "old a"
    transaction.install_directory(staging, destination, lambda path: None)
    assert (destination / "a").read_text() == "new a"


@pytest.mark.parametrize("allow_recovery", [False, True])
def test_recovery_validation_holds_lock_and_precedes_mutation(
    tmp_path, monkeypatch, allow_recovery
):
    destination, staging = _directories(tmp_path)

    def reject_installed(path):
        if path == destination:
            raise ValueError("leave an interrupted replacement")

    def interrupted_recovery(*_args):
        raise PermissionError("recovery unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(transaction, "_recover", interrupted_recovery)
        with pytest.raises(transaction.DirectoryTransactionError, match="recoverable"):
            transaction.install_directory(staging, destination, reject_installed)
    journal = transaction._journal_path(destination)
    held = {path: path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()}
    fresh = tmp_path / "fresh"
    fresh.mkdir()
    (fresh / "result").write_text("verified new result")
    events = []

    def validate_recovery(path):
        assert path == destination and journal.exists()
        with (
            pytest.raises(transaction.DirectoryTransactionError, match="another writer"),
            transaction.destination_lock(path),
        ):
            pytest.fail("recovery validation must run while the destination is locked")
        events.append("recovery validation")
        if not allow_recovery:
            raise ValueError("unowned pending transaction")

    def validate_destination(path):
        assert not journal.exists()
        assert (path / "a").read_text() == "old a"
        events.append("destination validation")

    if allow_recovery:
        transaction.install_directory(
            fresh,
            destination,
            lambda _path: None,
            validate_recovery=validate_recovery,
            validate_destination=validate_destination,
        )
        assert events == ["recovery validation", "destination validation"]
        assert (destination / "result").read_text() == "verified new result"
    else:
        with pytest.raises(ValueError, match="unowned"):
            transaction.install_directory(
                fresh,
                destination,
                lambda _path: None,
                validate_recovery=validate_recovery,
                validate_destination=validate_destination,
            )
        assert events == ["recovery validation"]
        for path, original in held.items():
            assert path.is_file() and path.read_bytes() == original
        assert (fresh / "result").read_text() == "verified new result"


def test_a_lock_writes_nothing_beside_what_it_guards_and_one_path_is_one_lock(tmp_path):
    destination, _ = _directories(tmp_path)
    before = sorted(p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*"))
    with transaction.destination_lock(destination):
        # The lock lives in the machine's lock folder, so taking it adds nothing to the data.
        assert transaction.lock_path(destination).parent == transaction.LOCK_FOLDER
        assert sorted(p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*")) == before
        # The extended-length spelling of the same directory is the same lock.
        extended = Path(transaction._EXTENDED + str(destination.resolve()))
        assert transaction.lock_path(extended) == transaction.lock_path(destination)
        with (
            pytest.raises(transaction.DirectoryTransactionError, match="another writer"),
            transaction.destination_lock(extended),
        ):
            pytest.fail("one directory must be one lock however its path is spelled")
    assert sorted(p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*")) == before


def _hold_first_byte(stream, *, held: bool) -> None:
    stream.seek(0)
    if os.name == "nt":
        import msvcrt

        msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK if held else msvcrt.LK_UNLCK, 1)
    else:
        import fcntl

        fcntl.flock(stream.fileno(), (fcntl.LOCK_EX | fcntl.LOCK_NB) if held else fcntl.LOCK_UN)


def test_a_cold_lock_another_caller_holds_is_waited_for_not_written_into(tmp_path, monkeypatch):
    """A caller that found its lock file empty wrote a byte into it before locking; where
    another caller had meanwhile created the file and locked that byte, Windows refused the
    write and the caller failed instead of waiting (the review of 31c3a68f, REP-03: 7 of 256
    calls on fresh lock files failed, none of 256 on existing ones)."""

    monkeypatch.setattr(transaction, "LOCK_FOLDER", tmp_path / "locks")
    destination = tmp_path / "delivery"
    path = transaction.lock_path(destination)
    path.parent.mkdir()
    # The first caller's state the moment it holds the lock of a file it has just created.
    with path.open("a+b") as holder:
        _hold_first_byte(holder, held=True)
        with (
            pytest.raises(transaction.DirectoryTransactionError, match="another writer"),
            transaction.destination_lock(destination),
        ):
            pytest.fail("a lock another caller holds must not be taken")
        release = threading.Timer(0.3, _hold_first_byte, [holder], {"held": False})
        release.start()
        try:
            with transaction.destination_lock(destination, wait_seconds=30):
                pass
        finally:
            release.join()
    assert path.stat().st_size == 0


def test_cold_callers_racing_for_fresh_locks_take_them_in_turn(tmp_path, monkeypatch):
    monkeypatch.setattr(transaction, "LOCK_FOLDER", tmp_path / "locks")
    start, inside = threading.Barrier(2), threading.Lock()
    errors: list[str] = []
    overlaps: list[Path] = []

    def take(slot: Path) -> None:
        start.wait(timeout=30)
        try:
            with transaction.destination_lock(slot, wait_seconds=30):
                if not inside.acquire(blocking=False):
                    overlaps.append(slot)
                    return
                time.sleep(0.001)
                inside.release()
        except Exception as exc:
            errors.append(repr(exc))

    with ThreadPoolExecutor(max_workers=2) as pool:
        for number in range(128):
            slot = tmp_path / f"slot-{number}"
            list(pool.map(take, [slot, slot]))
    assert errors == [] and overlaps == []


_RACER = """
import json, os, sys, time
from pathlib import Path
from mining_pipeline.core.datasets.directory_transaction import LOCK_FOLDER, destination_lock

root, start, count = Path(sys.argv[1]), float(sys.argv[2]), int(sys.argv[3])
assert LOCK_FOLDER.parent == Path(os.environ["TMP"]), LOCK_FOLDER
errors, overlaps = [], 0
for number in range(count):
    # Every process reaches each fresh lock at the same moment, not only the first.
    while time.time() < start + 0.04 * number:
        time.sleep(0.0005)
    marker = root / f"inside-{number}"
    try:
        with destination_lock(root / f"slot-{number}", wait_seconds=60):
            try:
                handle = os.open(marker, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except FileExistsError:
                overlaps += 1
                continue
            time.sleep(0.002)
            os.close(handle)
            os.remove(marker)
    except Exception as exc:
        errors.append(f"{type(exc).__name__}: {exc}")
print(json.dumps({"errors": errors, "overlaps": overlaps}))
"""


def test_cold_processes_racing_for_fresh_locks_take_them_in_turn(tmp_path):
    """Separate processes, each with no lock file yet, start on the same fresh locks at once."""

    temporary = tmp_path / "temp"
    temporary.mkdir()
    source = Path(transaction.__file__).resolve().parents[3]
    environment = {
        **os.environ,
        "TMP": str(temporary),
        "TEMP": str(temporary),
        "TMPDIR": str(temporary),
        "PYTHONPATH": os.pathsep.join([str(source), os.environ.get("PYTHONPATH", "")]),
    }
    start = time.time() + 3.0
    racers = [
        subprocess.Popen(
            [sys.executable, "-c", _RACER, str(tmp_path), str(start), "64"],
            env=environment,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        for _ in range(3)
    ]
    outcomes = []
    for racer in racers:
        out, err = racer.communicate(timeout=120)
        assert racer.returncode == 0, err
        outcomes.append(json.loads(out))
    assert outcomes == [{"errors": [], "overlaps": 0}] * 3


def test_reading_a_runs_ip_results_writes_nothing_into_the_run(tmp_path):
    from mining_pipeline.core.ip import storage

    output = tmp_path / "run" / "scientific"
    (output / "inversion").mkdir(parents=True)
    (output / "inversion" / "model.txt").write_text("cells")
    before = {p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*") if p.is_file()}
    with storage.read_collection(output, "TEST", "3D"):
        pass
    after = {p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*") if p.is_file()}
    assert after == before
