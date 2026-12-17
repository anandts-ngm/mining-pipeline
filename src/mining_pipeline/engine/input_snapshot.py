"""Phase-scoped, content-bound input inventories."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Self

from pydantic import BaseModel, ConfigDict, StringConstraints, field_validator, model_validator

from mining_pipeline.core.datasets import paths
from mining_pipeline.core.datasets.fingerprints import sha256_file

Sha256 = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]

# Windows exposes no reliable stat change token for this cache key: a same-size overwrite can
# retain file identity and creation time, while modification time can be restored by a copier.
_SAFE_METADATA_CACHE_REUSE = os.name != "nt"


class InputStatus(StrEnum):
    """Pre-execution disposition; parser failures are recorded on the phase outcome."""

    CONSUMED = "consumed"
    EXCLUDED = "excluded"
    MISSING = "missing"
    FAILED = "failed"


#: The source key of a file a run bound because its native specification names it.
NATIVE_SOURCE = "native_source"


@dataclass(frozen=True, slots=True)
class InputCandidate:
    """One path selected, excluded, or expected by phase input resolution."""

    source_key: str
    configured_path: str
    path: Path | None = None
    status: InputStatus = InputStatus.CONSUMED
    reason: str = ""


class InputSnapshotEntry(BaseModel):
    """Content identity and disposition of one phase input."""

    model_config = ConfigDict(extra="forbid", frozen=True, revalidate_instances="always")

    source_keys: tuple[str, ...]
    configured_path: str
    resolved_path: str | None = None
    status: InputStatus
    sha256: Sha256 | None = None
    size_bytes: int | None = None
    reason: str = ""

    @field_validator("source_keys")
    @classmethod
    def _source_keys_are_unique(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if not value or tuple(sorted(set(value))) != value:
            raise ValueError("source_keys must be non-empty, sorted, and unique")
        return value

    @model_validator(mode="after")
    def _identity_matches_status(self) -> Self:
        resolved = self.resolved_path is not None
        identified = self.sha256 is not None and self.size_bytes is not None
        if self.status in {InputStatus.CONSUMED, InputStatus.EXCLUDED}:
            if not resolved or not identified:
                raise ValueError("resolved inputs require path, hash, and size")
        elif identified:
            raise ValueError("missing or failed inputs cannot claim a content identity")
        if self.size_bytes is not None and self.size_bytes < 0:
            raise ValueError("input size cannot be negative")
        if self.status is not InputStatus.CONSUMED and not self.reason:
            raise ValueError("non-consumed inputs require a reason")
        return self


class InputSnapshot(BaseModel):
    """Canonical inventory used to bind a phase execution to its exact inputs."""

    model_config = ConfigDict(extra="forbid", frozen=True, revalidate_instances="always")

    phase_id: str
    entries: tuple[InputSnapshotEntry, ...]
    snapshot_sha256: Sha256

    @model_validator(mode="after")
    def _digest_is_canonical(self) -> Self:
        if self.snapshot_sha256 != snapshot_digest(self.phase_id, self.entries):
            raise ValueError("input snapshot digest is inconsistent")
        return self


class InputSnapshotError(RuntimeError):
    """A configured input could not be inventoried truthfully."""


class InputHashCache:
    """Persistent content hashes keyed by stable local file metadata."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._connection = sqlite3.connect(self.path, timeout=30)
        self._connection.execute(
            """
            CREATE TABLE IF NOT EXISTS input_hashes (
                path TEXT PRIMARY KEY,
                size_bytes INTEGER NOT NULL,
                mtime_ns INTEGER NOT NULL,
                ctime_ns INTEGER NOT NULL,
                file_id INTEGER NOT NULL,
                sha256 TEXT NOT NULL
            )
            """
        )

    def close(self) -> None:
        self._connection.close()

    def __enter__(self) -> InputHashCache:
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()

    def sha256(self, path: Path) -> tuple[str, int]:
        candidate = paths.accessible_path(Path(path)).resolve(strict=True)
        before = candidate.stat()
        key = os.path.normcase(str(candidate))
        metadata = (
            before.st_size,
            before.st_mtime_ns,
            before.st_ctime_ns,
            before.st_ino,
        )
        if _SAFE_METADATA_CACHE_REUSE:
            row = self._connection.execute(
                "SELECT size_bytes, mtime_ns, ctime_ns, file_id, sha256 "
                "FROM input_hashes WHERE path=?",
                (key,),
            ).fetchone()
            if row is not None and tuple(row[:4]) == metadata:
                return str(row[4]), before.st_size

        value = sha256_file(candidate)
        after = candidate.stat()
        if (
            before.st_size,
            before.st_mtime_ns,
            before.st_ctime_ns,
            before.st_ino,
        ) != (
            after.st_size,
            after.st_mtime_ns,
            after.st_ctime_ns,
            after.st_ino,
        ):
            raise InputSnapshotError(f"input changed while it was being hashed: {candidate}")
        if not _SAFE_METADATA_CACHE_REUSE:
            # A row that can never be reused would only add a committed write per verified file.
            return value, before.st_size
        with self._connection:
            self._connection.execute(
                """
                INSERT INTO input_hashes(path, size_bytes, mtime_ns, ctime_ns, file_id, sha256)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(path) DO UPDATE SET
                    size_bytes=excluded.size_bytes,
                    mtime_ns=excluded.mtime_ns,
                    ctime_ns=excluded.ctime_ns,
                    file_id=excluded.file_id,
                    sha256=excluded.sha256
                """,
                (key, *metadata, value),
            )
        return value, before.st_size


def build_input_snapshot(
    phase_id: str,
    candidates: Iterable[InputCandidate],
    *,
    cache: InputHashCache,
) -> InputSnapshot:
    """Hash resolved candidates and preserve every missing/excluded/failed disposition."""

    grouped: dict[str, list[InputCandidate]] = {}
    unresolved: list[InputCandidate] = []
    for candidate in candidates:
        if candidate.path is None:
            unresolved.append(candidate)
            continue
        try:
            identity = os.path.normcase(
                str(paths.accessible_path(candidate.path).resolve(strict=True))
            )
        except OSError:
            unresolved.append(
                InputCandidate(
                    source_key=candidate.source_key,
                    configured_path=candidate.configured_path,
                    status=InputStatus.MISSING,
                    reason=candidate.reason or "configured path does not resolve",
                )
            )
            continue
        grouped.setdefault(identity, []).append(candidate)

    entries: list[InputSnapshotEntry] = []
    for identity, duplicates in sorted(grouped.items()):
        statuses = {item.status for item in duplicates}
        status = InputStatus.CONSUMED if InputStatus.CONSUMED in statuses else InputStatus.EXCLUDED
        reason = "; ".join(sorted({item.reason for item in duplicates if item.reason}))
        path = duplicates[0].path
        assert path is not None
        try:
            if not paths.accessible_path(path).is_file():
                raise OSError("resolved input is not a regular file")
            sha256, size = cache.sha256(path)
        except (OSError, InputSnapshotError) as exc:
            entries.append(
                InputSnapshotEntry(
                    source_keys=tuple(sorted({item.source_key for item in duplicates})),
                    configured_path=duplicates[0].configured_path,
                    resolved_path=identity,
                    status=InputStatus.FAILED,
                    reason=str(exc),
                )
            )
            continue
        entries.append(
            InputSnapshotEntry(
                source_keys=tuple(sorted({item.source_key for item in duplicates})),
                configured_path=duplicates[0].configured_path,
                resolved_path=identity,
                status=status,
                sha256=sha256,
                size_bytes=size,
                reason=reason,
            )
        )

    for candidate in sorted(unresolved, key=lambda item: (item.source_key, item.configured_path)):
        status = candidate.status
        if status in {InputStatus.CONSUMED, InputStatus.EXCLUDED}:
            status = InputStatus.MISSING
        entries.append(
            InputSnapshotEntry(
                source_keys=(candidate.source_key,),
                configured_path=candidate.configured_path,
                status=status,
                reason=candidate.reason or "configured input is unavailable",
            )
        )

    ordered = tuple(
        sorted(
            entries,
            key=lambda item: (
                item.resolved_path or "",
                item.configured_path,
                item.source_keys,
                item.status.value,
            ),
        )
    )
    return InputSnapshot(
        phase_id=phase_id,
        entries=ordered,
        snapshot_sha256=snapshot_digest(phase_id, ordered),
    )


def snapshot_digest(phase_id: str, entries: Iterable[InputSnapshotEntry]) -> str:
    payload = {
        "phase_id": phase_id,
        "entries": [entry.model_dump(mode="json") for entry in entries],
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()
