"""Creating files in a raw archive without ever replacing, moving or deleting what it holds."""

from __future__ import annotations

import hashlib
import os
import shutil
from pathlib import Path

from mining_pipeline.core.datasets import paths

_CHUNK = 1 << 20


class AddOnlyError(RuntimeError):
    """A file could not be added without touching one the archive already holds."""


def os_path(path: Path) -> Path:
    """The path to hand the operating system: past MAX_PATH on Windows, links not followed."""

    return paths.accessible_path(path, resolve=False)


def sha256_and_size(path: Path) -> tuple[str, int]:
    digest = hashlib.sha256()
    size = 0
    with os_path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(_CHUNK), b""):
            digest.update(chunk)
            size += len(chunk)
    return digest.hexdigest(), size


def place(staged: Path, target: Path, *, sha256: str, size: int, mtime: float | None) -> None:
    """Create ``target`` from a verified staged file, then remove the staged copy.

    A hard link is created exclusively and costs nothing on the same volume; elsewhere the file
    is copied with an exclusive create. Either way an existing target is never replaced.
    """

    os_path(target.parent).mkdir(parents=True, exist_ok=True)
    if mtime is not None:
        os.utime(os_path(staged), (mtime, mtime))
    try:
        os.link(os_path(staged), os_path(target))
    except FileExistsError as error:
        raise AddOnlyError(f"{target} already exists; nothing was replaced") from error
    except OSError:
        with os_path(staged).open("rb") as reader, os_path(target).open("xb") as writer:
            shutil.copyfileobj(reader, writer, _CHUNK)
        if mtime is not None:
            os.utime(os_path(target), (mtime, mtime))
    if sha256_and_size(target) != (sha256, size):
        # The file was created by this call a moment ago and holds the wrong bytes; removing it
        # takes nothing the archive held before, whereas keeping it would file corrupt data.
        os_path(target).unlink()
        raise AddOnlyError(f"{target} did not receive the bytes that were verified")
    os_path(staged).unlink()


def write_new_text(target: Path, text: str) -> None:
    """Write a new UTF-8 text file; an existing file of that name stops the write."""

    os_path(target.parent).mkdir(parents=True, exist_ok=True)
    try:
        with os_path(target).open("x", encoding="utf-8", newline="") as stream:
            stream.write(text)
    except FileExistsError as error:
        raise AddOnlyError(f"{target} already exists; nothing was replaced") from error
