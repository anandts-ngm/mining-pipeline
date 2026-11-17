"""Replacement failures preserve both the original data and interrupted writes."""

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
