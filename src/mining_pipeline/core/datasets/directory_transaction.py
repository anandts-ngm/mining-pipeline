"""Recoverable replacement of a verified directory, including locked synced-folder roots."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from tempfile import gettempdir
from typing import Any

from mining_pipeline.core.datasets import paths
from mining_pipeline.core.datasets.atomic import atomic_bytes
from mining_pipeline.core.datasets.run_artifacts import has_symlink_component


class DirectoryTransactionError(RuntimeError):
    """A directory replacement is busy or requires recovery before another write."""


def _safe(path: Path) -> Path:
    if has_symlink_component(path) or path.is_symlink():
        raise DirectoryTransactionError(f"transaction path contains a symlink: {path}")
    return path.resolve()


#: Where destination locks live: one folder of this machine's temporary directory, never beside
#: the data they guard. A lock file beside its destination changed the files of whatever held
#: it: a reader of a sealed run's IP results (``core/ip/storage.read_collection``) added one to
#: the run, which then failed its seal, and a synced folder carried it to every machine.
LOCK_FOLDER = Path(gettempdir()) / "mining-pipeline-locks"
#: Windows' extended-length path prefixes, for a drive path and for a share.
_EXTENDED = "\\\\?\\"
_EXTENDED_UNC = "\\\\?\\UNC\\"


def lock_path(destination: Path) -> Path:
    r"""The lock file of ``destination``: one per directory however its path is spelled, the
    extended-length form (``\\?\C:\...``) and the usual one alike."""

    text = str(destination.resolve())
    if text.startswith(_EXTENDED_UNC):
        text = "\\\\" + text[len(_EXTENDED_UNC) :]
    elif text.startswith(_EXTENDED):
        text = text[len(_EXTENDED) :]
    key = hashlib.sha256(os.path.normcase(text).encode()).hexdigest()[:16]
    return LOCK_FOLDER / f"{key}.lock"


@contextmanager
def destination_lock(destination: Path, *, wait_seconds: float = 0) -> Iterator[None]:
    path = lock_path(destination)
    path.parent.mkdir(parents=True, exist_ok=True)
    # Keep the inode: unlinking a lock file can give concurrent writers different locks. Nothing
    # is ever written into the file. The lock is on its first byte whether or not the file holds
    # one, since Windows locks a range past the end of a file as it locks one within it. A caller
    # that wrote that byte into a file it found empty was refused the write, and failed instead of
    # waiting, wherever another caller had meanwhile locked the byte (the review of 31c3a68f,
    # REP-03).
    with path.open("a+b") as stream:
        stream.seek(0)
        deadline = time.monotonic() + wait_seconds
        while True:
            try:
                if os.name == "nt":
                    import msvcrt

                    msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError as exc:
                if time.monotonic() >= deadline:
                    raise DirectoryTransactionError(f"another writer owns {destination}") from exc
                time.sleep(min(0.05, max(0.0, deadline - time.monotonic())))
        try:
            yield
        finally:
            stream.seek(0)
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


def _journal_path(destination: Path) -> Path:
    key = hashlib.sha256(os.path.normcase(destination.name).encode()).hexdigest()[:16]
    return destination.parent / f".tx-{key}.json"


def _write(path: Path, document: dict) -> None:
    atomic_bytes(path, json.dumps(document).encode("utf8"))


def _child(root: Path, name: str) -> Path:
    if not name or Path(name).name != name or name in {".", ".."} or "/" in name or "\\" in name:
        raise DirectoryTransactionError("invalid transaction entry")
    path = _safe(root / name)
    if path.parent != root.resolve():
        raise DirectoryTransactionError("transaction entry escapes its directory")
    return path


def _recover(destination: Path, journal: Path) -> None:
    document = json.loads(_safe(journal).read_text(encoding="utf8"))
    if document.get("version") != 1 or document.get("destination") != destination.name:
        raise DirectoryTransactionError("transaction journal does not match its destination")
    backup = _child(destination.parent, document["backup"])
    if (
        not backup.name.startswith(".tx-backup-")
        or document.get("mode") not in {"swap", "contents"}
        or document.get("state") not in {"prepared", "recovering", "committed"}
    ):
        raise DirectoryTransactionError("invalid transaction recovery state")
    if document["state"] == "committed":
        if backup.exists():
            if any(p.is_symlink() for p in backup.rglob("*")):
                raise DirectoryTransactionError("backup contains a symlink")
            # A delivery may hold a run's read-only file shared with the content store
            # (``files.adopt_file``), which only ``remove_tree`` removes without lifting the
            # attribute from the run's own name.
            paths.remove_tree(backup)
        journal.unlink()
        return

    if document["state"] == "prepared":
        document["state"] = "recovering"
        document["recovery_phase"] = "evacuate"
        document["failed"] = f".tx-interrupted-{uuid.uuid4().hex[:12]}"
        document["evacuate_destination"] = backup.exists() or (
            not document["had_destination"] and document.get("install_started")
        )
        document["evacuate_entries"] = sorted(
            set(document["install_entries"])
            | ({p.name for p in backup.iterdir()} if backup.is_dir() else set())
        )
        _write(journal, document)
    failed = _child(destination.parent, document["failed"])
    if not failed.name.startswith(".tx-interrupted-"):
        raise DirectoryTransactionError("invalid recovery preservation path")

    def preserve(path: Path) -> None:
        if path.exists():
            failed.mkdir(exist_ok=True)
            parked = _child(failed, path.name)
            if parked.exists():
                raise DirectoryTransactionError(f"concurrent write during recovery: {path}")
            path.rename(parked)

    # Finish evacuating before restoring anything. Repeating either phase after a crash is safe.
    if document["recovery_phase"] == "evacuate":
        if document["mode"] == "swap":
            if document["evacuate_destination"]:
                preserve(destination)
        else:
            for name in document["evacuate_entries"]:
                preserve(_child(destination, name))
        document["recovery_phase"] = "restore"
        _write(journal, document)
    if document["recovery_phase"] != "restore":
        raise DirectoryTransactionError("invalid recovery phase")
    if backup.exists():
        if document["mode"] == "swap":
            if destination.exists():
                raise DirectoryTransactionError(f"concurrent write during recovery: {destination}")
            backup.rename(destination)
        else:
            for entry in tuple(backup.iterdir()):
                original = _child(destination, entry.name)
                if original.exists():
                    raise DirectoryTransactionError(f"concurrent write during recovery: {original}")
                entry.rename(original)
            backup.rmdir()
    journal.unlink()


def recover_directory(destination: Path) -> None:
    """Restore an interrupted replacement; never discard unverified installed bytes."""
    destination = _safe(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with destination_lock(destination):
        journal = _journal_path(destination)
        if journal.exists():
            _recover(destination, journal)


def install_directory(
    staging: Path,
    destination: Path,
    verify: Callable[[Path], object],
    *,
    contents_only: bool = False,
    validate_destination: Callable[[Path], object] | None = None,
    validate_recovery: Callable[[Path], object] | None = None,
) -> None:
    """Verify, install, verify again, then retire the previous version.

    The journal precedes each destructive transition. Recovery preserves partial replacements
    separately because another application may have written to them before a failure.
    A product's recovery validator runs under the destination lock before an existing
    journal can move or retire any generation.
    """
    staging, destination = _safe(staging), _safe(destination)
    if (
        staging == destination
        or staging.is_relative_to(destination)
        or destination.is_relative_to(staging)
        or not staging.is_dir()
    ):
        raise DirectoryTransactionError("staging and destination must be separate directories")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with destination_lock(destination):
        journal = _journal_path(destination)
        if journal.exists():
            if validate_recovery is not None:
                validate_recovery(destination)
            _recover(destination, journal)
        if validate_destination is not None:
            validate_destination(destination)
        for root in (staging, destination):
            if root.exists() and any(p.is_symlink() for p in root.rglob("*")):
                raise DirectoryTransactionError(f"transaction directory contains a symlink: {root}")
        verify(staging)
        backup = destination.parent / f".tx-backup-{uuid.uuid4().hex[:12]}"
        document: dict[str, Any] = {
            "version": 1,
            "destination": destination.name,
            "backup": backup.name,
            "mode": "contents" if contents_only else "swap",
            "state": "prepared",
            "had_destination": destination.exists(),
            "install_started": False,
            "install_entries": [],
        }
        _write(journal, document)
        try:
            if not contents_only and destination.exists():
                try:
                    os.replace(destination, backup)
                except PermissionError:
                    contents_only = True
                    document["mode"] = "contents"
                    _write(journal, document)
            if contents_only:
                destination.mkdir(exist_ok=True)
                backup.mkdir()
                for entry in tuple(destination.iterdir()):
                    entry.rename(_child(backup, entry.name))
                for entry in sorted(staging.iterdir()):
                    document["install_entries"].append(entry.name)
                    _write(journal, document)
                    target = _child(destination, entry.name)
                    if entry.is_dir():
                        shutil.copytree(entry, target)
                    else:
                        shutil.copy2(entry, target)
            else:
                document["install_started"] = True
                _write(journal, document)
                os.replace(staging, destination)
            verify(destination)
            document["state"] = "committed"
            _write(journal, document)
        except BaseException as exc:
            try:
                _recover(destination, journal)
            except (OSError, ValueError, DirectoryTransactionError) as recovery_error:
                raise DirectoryTransactionError(
                    f"replacement interrupted; originals remain recoverable through {journal}: "
                    f"{recovery_error}"
                ) from exc
            raise
        # The committed journal makes deferred cleanup safe on the next invocation.
        with suppress(OSError):
            _recover(destination, journal)
