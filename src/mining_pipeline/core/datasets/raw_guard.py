"""Raw-data read-only enforcement and integrity verification.

Invariant #1: raw is read-only. Nothing in the pipeline may open a path inside the
raw archive in a write mode, and at the start of every real run we re-verify that
the raw files' SHA-256 checksums are unchanged from the archived register.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Collection, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import IO, TYPE_CHECKING, Any

from mining_pipeline.core.datasets import paths

if TYPE_CHECKING:
    from mining_pipeline.config import InputRecord

_WRITE_TOKENS = ("w", "a", "x", "+")
_CHUNK = 1024 * 1024  # 1 MiB
_DUPLICATE_FOLDER = re.compile(r" \(\d+\)$")
_DIRECTORY_DATASET_SUFFIXES = frozenset({".gdb"})


class RawReadOnlyError(RuntimeError):
    """Raised on any attempt to open/modify a raw archive path for writing."""


class RawIntegrityError(RuntimeError):
    """Raised when a raw file's checksum no longer matches the recorded value."""


def _is_within(path: Path, root: Path) -> bool:
    try:
        Path(path).resolve().relative_to(Path(root).resolve())
        return True
    except ValueError:
        return False


def assert_not_raw_write(path: Path, raw_root: Path) -> None:
    """Refuse to designate a write target inside the raw archive."""
    if _is_within(path, raw_root):
        raise RawReadOnlyError(
            f"Refusing to write inside the raw archive: {path}\n"
            f"Raw data is read-only; write working copies under the output root instead."
        )


def open_raw(path: Path, mode: str = "rb", raw_root: Path | None = None, **kwargs: Any) -> IO[Any]:
    """Open a raw file, but only ever for reading.

    Any write/append/exclusive/update mode raises :class:`RawReadOnlyError`. If
    ``raw_root`` is given, the path is also asserted to live inside it.
    """
    if any(tok in mode for tok in _WRITE_TOKENS):
        raise RawReadOnlyError(f"Refusing to open raw file in write mode {mode!r}: {path}")
    if raw_root is not None and not _is_within(path, raw_root):
        raise RawReadOnlyError(f"{path} is not inside the raw archive {raw_root}")
    return open(path, mode, **kwargs)  # noqa: SIM115 - caller manages the handle


def compute_sha256(path: Path) -> str:
    """Streaming SHA-256 of a file (hex digest)."""
    h = hashlib.sha256()
    with open(paths.windows_long_path(path), "rb") as f:
        for chunk in iter(lambda: f.read(_CHUNK), b""):
            h.update(chunk)
    return h.hexdigest()


def is_registered_dataset(path: Path) -> bool:
    """Return whether ``path`` is a file or a supported directory-backed dataset."""

    candidate = Path(path)
    return candidate.is_file() or (
        candidate.is_dir() and candidate.suffix.casefold() in _DIRECTORY_DATASET_SUFFIXES
    )


def iter_dataset_files(path: Path) -> Iterator[Path]:
    """Yield the physical files that make up one registered dataset."""

    candidate = Path(path)
    if candidate.is_file():
        yield candidate
    elif is_registered_dataset(candidate):
        yield from iter_files(candidate)


def dataset_size_bytes(path: Path) -> int:
    """Return the complete byte size of a file or directory-backed dataset."""

    return sum(paths.accessible_path(item).stat().st_size for item in iter_dataset_files(path))


def compute_dataset_sha256(path: Path) -> str:
    """Hash a file or an ordered directory dataset, including member paths and sizes."""

    candidate = Path(path)
    if candidate.is_file():
        return compute_sha256(candidate)
    if not is_registered_dataset(candidate):
        raise RawIntegrityError(f"unsupported registered dataset: {path}")
    digest = hashlib.sha256()
    for member in iter_files(candidate):
        relative = member.relative_to(candidate).as_posix().encode("utf-8")
        size = paths.accessible_path(member).stat().st_size
        digest.update(relative)
        digest.update(b"\0")
        digest.update(str(size).encode("ascii"))
        digest.update(b"\0")
        with open(paths.windows_long_path(member), "rb") as stream:
            for chunk in iter(lambda: stream.read(_CHUNK), b""):
                digest.update(chunk)
    return digest.hexdigest()


@dataclass(frozen=True)
class ChecksumRecord:
    """One row of the SHA-256 checksum register."""

    filename: str
    relative_path: str
    sha256: str
    size_bytes: int


def iter_files(root: Path) -> Iterator[Path]:
    """Yield every file under ``root`` (recursively), sorted for determinism."""
    yield from paths.iter_file_paths(Path(root))


def iter_registered_datasets(root: Path) -> Iterator[Path]:
    """Yield files plus supported directory-backed datasets below ``root``."""

    root = Path(root)
    yield from iter_files(root)
    if root.is_dir():
        yield from sorted(
            path
            for path in root.rglob("*")
            if path.is_dir() and path.suffix.casefold() in _DIRECTORY_DATASET_SUFFIXES
        )


def unique_basename_index(
    raw_root: Path, *, required: Collection[str] | None = None
) -> dict[str, Path]:
    """Resolve one raw path per basename, rejecting an ambiguous archive.

    Not called by the pipeline. Runs bind inputs through :func:`registered_input_index`, which
    honours a record's ``relative_path`` and tolerates repeated basenames (one ``license.gpkg``
    per daily QField package). Checking archive health with this function instead reports
    collisions that never affect a run - use ``registered_input_index`` for that.

    ``required`` limits the ambiguity check to the basenames that actually have to bind - the
    register's filenames. Without it the check demands global uniqueness, so an archive is refused
    outright because two subject folders each ship a ``README.md``, or because two passport
    sidecars describe different files of the same name. Neither is an input, and neither makes a
    registered input ambiguous. A colliding name outside ``required`` is simply left unbound rather
    than resolved to an arbitrary one of its candidates.
    """

    root = Path(raw_root)
    if not root.is_dir():
        return {}
    grouped: dict[str, list[Path]] = {}
    for path in iter_files(root):
        grouped.setdefault(path.name.casefold(), []).append(path)
    ambiguous = {name for name, paths in grouped.items() if len(paths) > 1}
    if required is not None:
        wanted = {str(name).casefold() for name in required}
        grouped = {name: paths for name, paths in grouped.items() if name in wanted}
        ambiguous &= wanted
    collisions = {name: grouped[name] for name in ambiguous}
    if collisions:
        examples = []
        for paths in list(collisions.values())[:10]:
            relative = sorted(path.relative_to(root).as_posix() for path in paths)
            examples.append(f"{paths[0].name}: {', '.join(relative)}")
        suffix = "" if len(collisions) <= 10 else f"; plus {len(collisions) - 10} more"
        raise RawIntegrityError(
            "raw archive contains duplicate basenames and cannot bind registered inputs "
            f"unambiguously ({len(collisions)} collision(s)): {'; '.join(examples)}{suffix}"
        )
    return {paths[0].name: paths[0] for paths in grouped.values()}


def registered_input_index(raw_root: Path, records: Collection[InputRecord]) -> dict[str, Path]:
    """Resolve configured records, preferring their exact archive-relative paths.

    A field archive commonly contains one ``license.gpkg`` in every daily QField package. That
    does not make the selected licence source ambiguous when the register states its exact path.
    Records without ``relative_path`` retain the strict legacy basename binding.
    """

    root = Path(raw_root)
    grouped: dict[str, tuple[Path, ...]] = {}
    candidates: dict[str, list[Path]] = {}
    if root.is_dir():
        for path in iter_registered_datasets(root):
            candidates.setdefault(path.name.casefold(), []).append(path)
        grouped = {name: tuple(paths) for name, paths in candidates.items()}
    resolved: dict[str, Path] = {}
    for record in records:
        candidate = resolve_registered_input(
            root,
            record,
            candidates=grouped.get(record.filename.casefold(), ()),
        )
        if candidate is not None:
            resolved[record.filename] = candidate
    return resolved


def resolve_registered_input(
    raw_root: Path,
    record: InputRecord,
    *,
    candidates: Collection[Path] | None = None,
) -> Path | None:
    """Resolve one record without silently choosing between byte-different duplicates."""

    root = Path(raw_root)
    if record.relative_path:
        candidate = root.joinpath(*Path(record.relative_path).parts)
        if not _is_within(candidate, root):
            raise RawIntegrityError(
                f"registered relative path escapes the raw archive: {record.relative_path}"
            )
        return candidate if is_registered_dataset(candidate) else None

    matches = tuple(
        candidates
        if candidates is not None
        else (
            path
            for path in iter_registered_datasets(root)
            if path.name.casefold() == record.filename.casefold()
        )
    )
    if not matches:
        return None
    scoped = tuple(
        path
        for path in matches
        if path.relative_to(root).parts[0].casefold() == record.evidence_group.casefold()
    )
    if scoped:
        matches = scoped
    if len(matches) == 1:
        return matches[0]

    sizes = {dataset_size_bytes(path) for path in matches}
    hashes = {compute_dataset_sha256(path) for path in matches} if len(sizes) == 1 else set()
    if len(hashes) != 1:
        relative = sorted(path.relative_to(root).as_posix() for path in matches)
        raise RawIntegrityError(
            f"registered input {record.filename!r} has byte-different candidate paths: {relative}"
        )

    def canonical_key(path: Path) -> tuple[int, int, str]:
        relative = path.relative_to(root)
        duplicate_markers = sum(
            _DUPLICATE_FOLDER.search(part) is not None for part in relative.parts[:-1]
        )
        return duplicate_markers, len(relative.parts), relative.as_posix().casefold()

    return min(matches, key=canonical_key)


def build_checksum_records(raw_root: Path) -> list[ChecksumRecord]:
    """Compute checksum records for every file currently in the raw archive."""
    raw_root = Path(raw_root)
    records: list[ChecksumRecord] = []
    for p in iter_files(raw_root):
        records.append(
            ChecksumRecord(
                filename=p.name,
                relative_path=p.relative_to(raw_root).as_posix(),
                sha256=compute_sha256(p),
                size_bytes=paths.accessible_path(p).stat().st_size,
            )
        )
    return records


@dataclass(frozen=True)
class IntegrityResult:
    """Outcome of verifying raw files against a previously-recorded checksum set."""

    ok: bool
    mismatched: list[str]
    missing: list[str]
    new: list[str]

    def summary(self) -> str:
        if self.ok:
            return "raw integrity OK"
        bits = []
        if self.mismatched:
            bits.append(f"{len(self.mismatched)} changed")
        if self.missing:
            bits.append(f"{len(self.missing)} missing")
        if self.new:
            bits.append(f"{len(self.new)} new/unregistered")
        return "raw integrity FAILED: " + ", ".join(bits)


def verify_against(raw_root: Path, expected: dict[str, str]) -> IntegrityResult:
    """Compare current raw checksums against ``expected`` (relative_path -> sha256).

    ``new`` files (present now but not in ``expected``) are reported but do not by
    themselves fail integrity - only changed or missing recorded files do.
    """
    current = {r.relative_path: r.sha256 for r in build_checksum_records(raw_root)}
    mismatched = sorted(k for k, v in expected.items() if k in current and current[k] != v)
    missing = sorted(k for k in expected if k not in current)
    new = sorted(k for k in current if k not in expected)
    ok = not mismatched and not missing
    return IntegrityResult(ok=ok, mismatched=mismatched, missing=missing, new=new)
