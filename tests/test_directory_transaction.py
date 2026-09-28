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
