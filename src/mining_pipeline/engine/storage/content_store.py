"""One stored copy of each file that sealed runs hold byte for byte alike (PER-02).

Off unless ``STORE_ENV`` names the store's folder. With it named, sealing a phase
(``run_storage.seal_and_finalize_phase``) offers the store each staged file of at least
``MINIMUM_BYTES`` before the phase moves into place. A file whose bytes the store already holds
becomes a hard link to the store's copy (a hit); any other file becomes the store's copy (a
miss). Either way the run keeps a whole, ordinary file at its own path, with the bytes, size and
SHA-256 its manifest records, so the run's seal checks and every reader of the run read it as
before, and a run copied elsewhere takes the bytes with it.

The store keeps each copy under its SHA-256 (``blobs/ab/abcd...``), read-only. Hard links share
one file, so a write into a stored copy would reach every run that holds it: nothing in the
pipeline writes into a sealed file, the read-only attribute refuses anything else, a run deleted
(``paths.remove_tree``) gives up its name without lifting the attribute from the others, and
formats a reader may open for writing in place (SQLite databases, QGIS projects) are never
shared. A copy is read again and checked against its name before it is linked into another run;
one whose bytes no longer match is moved aside (``corrupt/``) and never linked. A run linked to
it fails its seal check (``run_storage.check_sealed_artifacts``) rather than being read as
sealed.

Each copy is placed under a lock of its own (``directory_transaction.destination_lock``), so two
runs sealing the same bytes at once store one copy and link the other; a copy appears in the
store whole or not at all (a link made under a temporary name and renamed). The store reports
its hits, misses and the files it declined, and appends each placement to ``ledger.jsonl``, which
says which run holds which copy. Copies no run holds any more are the store's own cost; past
``limit_bytes`` the least recently placed are dropped (``trim``). A copy a run still holds costs
nothing beyond the run's own file and is never dropped.

A link needs the store and the runs on one volume; elsewhere a file is declined and kept as the
run wrote it.
"""

from __future__ import annotations

import json
import logging
import math
import os
import stat
import uuid
from collections import Counter
from collections.abc import Iterable
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Final

from mining_pipeline.core.datasets import paths
from mining_pipeline.core.datasets.directory_transaction import (
    DirectoryTransactionError,
    destination_lock,
)
from mining_pipeline.core.datasets.run_artifacts import RunOutputArtifact, sha256_file

#: The folder of the store; unset, sealing shares nothing.
STORE_ENV: Final[str] = "MINING_PIPELINE_CONTENT_STORE"
#: The most bytes, in GiB, of copies no run holds that the store keeps for later runs.
LIMIT_ENV: Final[str] = "MINING_PIPELINE_CONTENT_STORE_LIMIT_GIB"
#: Estimate from the data: of the 10.64 GB the laptop's 135 run folders held byte for byte
#: alike under separate file identities on 16 December 2026, files of 1 MiB or more held 9.05 GB
#: (85 %) in 236 contents, and the 7,389 smaller contents the remaining 1.59 GB.
MINIMUM_BYTES: Final[int] = 2**20
#: Judgement: room for the copies of several superseded runs' largest files (the largest
#: measured, a 100 Hz magnetic observations Parquet, is 2.66 GB).
DEFAULT_LIMIT_BYTES: Final[int] = 20 * 2**30
#: Formats a reader may open for writing where they stand: SQLite databases (a GeoPackage read
#: in place can be checkpointed into on close) and QGIS projects.
UNSHARED_SUFFIXES: Final[frozenset[str]] = frozenset(
    {".gpkg", ".sqlite", ".sqlite3", ".db", ".qgz", ".qgs"}
)
LEDGER_NAME: Final[str] = "ledger.jsonl"


@dataclass
class ContentStore:
    root: Path
    limit_bytes: int = DEFAULT_LIMIT_BYTES
    minimum_bytes: int = MINIMUM_BYTES
    #: What this store did since it was opened: ``linked`` (hits), ``stored`` (misses),
    #: ``declined`` (too small, a format never shared, or not linkable), ``corrupt`` (copies
    #: found not to match their name and moved aside) and ``dropped`` (by ``trim``).
    counts: Counter[str] = field(default_factory=Counter)
    #: The run files this store has shared, by the path the run's manifest records them under:
    #: ``linked`` or ``stored``.
    placed: dict[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.root = Path(os.path.abspath(self.root))

    @classmethod
    def configured(cls) -> ContentStore | None:
        """The store ``STORE_ENV`` names, with its limit from ``LIMIT_ENV``; None where unset."""

        folder = os.environ.get(STORE_ENV, "").strip()
        if not folder:
            return None
        limit = os.environ.get(LIMIT_ENV, "").strip()
        return cls(
            Path(folder).expanduser(),
            limit_bytes=int(float(limit) * 2**30) if limit else DEFAULT_LIMIT_BYTES,
        )

    def blob(self, sha256: str) -> Path:
        if len(sha256) != 64 or not all(c in "0123456789abcdef" for c in sha256):
            raise ValueError(f"not a SHA-256: {sha256!r}")
        return self.root / "blobs" / sha256[:2] / sha256

    def seal(self, stage: Path, sealed_files: Iterable[RunOutputArtifact], *, run: str) -> None:
        """Offer the store each file a phase being sealed holds in ``stage``, by the record the
        run's manifest will keep of it (``phases/<phase>/<path in the phase>``), then trim it.

        The store saves space and nothing else, so a file it cannot take, or a trim that fails,
        leaves the run's file as the run wrote it and the phase is sealed all the same."""

        log = logging.getLogger(__name__)
        for artifact in sealed_files:
            within = PurePosixPath(artifact.path).parts[2:]
            try:
                outcome = self.place(
                    Path(stage, *within), artifact.sha256, artifact.size_bytes, run=run
                )
            except OSError as exc:
                log.warning("content store did not take %s: %s", artifact.path, exc)
                outcome = self._count("declined")
            if outcome != "declined":
                self.placed[artifact.path] = outcome
        try:
            self.trim()
        except OSError as exc:
            log.warning("content store %s could not be trimmed: %s", self.root, exc)

    def record(self) -> dict[str, object]:
        """What a run's manifest keeps of the store's part in sealing it."""

        shared = sorted(self.placed)
        return {
            "store": str(self.root),
            "linked": [path for path in shared if self.placed[path] == "linked"],
            "stored": [path for path in shared if self.placed[path] == "stored"],
        }

    def place(self, path: Path, sha256: str, size: int, *, run: str = "") -> str:
        """Hold ``path``, whose bytes have ``sha256`` and ``size``, as one stored copy: ``linked``
        where it now is a link to the copy the store held, ``stored`` where it became that copy,
        ``declined`` where it is left as it was."""

        path = paths.accessible_path(path, resolve=False)
        if size < self.minimum_bytes or path.suffix.lower() in UNSHARED_SUFFIXES:
            return self._count("declined")
        blob = self.blob(sha256)
        blob.parent.mkdir(parents=True, exist_ok=True)
        with destination_lock(blob, wait_seconds=math.inf):
            if blob.exists():
                if _same_file(blob, path):
                    return self._count("linked")
                if self._intact(blob, sha256, size):
                    try:
                        _replace_with_link(blob, path)
                    except OSError:
                        return self._count("declined")
                    self._record("linked", sha256, size, run, path)
                    return self._count("linked")
            try:
                self._store(path, blob)
            except OSError:
                return self._count("declined")
            self._record("stored", sha256, size, run, path)
            return self._count("stored")

    def verify(self) -> list[str]:
        """The stored copies whose bytes no longer match their names, each moved aside."""

        found = []
        for blob in self._blobs():
            with destination_lock(blob, wait_seconds=math.inf):
                if blob.exists() and not self._intact(blob, blob.name, blob.stat().st_size):
                    found.append(blob.name)
        return found

    def held_bytes(self) -> int:
        """Bytes of the copies no run holds: the store's own cost."""

        return sum(status.st_size for _blob, status in self._own_copies())

    def trim(self) -> list[str]:
        """Drop the least recently placed copies no run holds until they fit ``limit_bytes``, and
        the names a writer cut off while storing a copy left behind."""

        self._clear_unfinished()
        own = dict(self._own_copies())
        last = self._last_placed()
        held = sum(status.st_size for status in own.values())
        dropped = []
        for blob in sorted(own, key=lambda item: (last.get(item.name, ""), item.name)):
            if held <= self.limit_bytes:
                break
            with destination_lock(blob, wait_seconds=math.inf):
                try:
                    status = blob.stat()
                except FileNotFoundError:
                    continue
                if status.st_nlink > 1:
                    continue
                os.chmod(blob, stat.S_IWRITE)
                blob.unlink()
            held -= status.st_size
            dropped.append(blob.name)
            self._record("dropped", blob.name, status.st_size, "", blob)
            self._count("dropped")
        return dropped

    def _intact(self, blob: Path, sha256: str, size: int) -> bool:
        if blob.stat().st_size == size and sha256_file(blob) == sha256:
            return True
        aside = self.root / "corrupt" / f"{blob.name}.{uuid.uuid4().hex}"
        aside.parent.mkdir(parents=True, exist_ok=True)
        os.replace(blob, aside)
        self._record("corrupt", blob.name, size, "", aside)
        self._count("corrupt")
        return False

    def _store(self, path: Path, blob: Path) -> None:
        incoming = self.root / "incoming" / f"{blob.name}.{uuid.uuid4().hex}"
        incoming.parent.mkdir(parents=True, exist_ok=True)
        os.link(path, incoming)
        try:
            # The attribute belongs to the file, not to one of its names: the run's own file is
            # read-only from here as well, before the copy can be seen in the store.
            os.chmod(incoming, stat.S_IREAD)
            os.replace(incoming, blob)
        except OSError:
            paths.unlink_one_name(incoming)
            with suppress(OSError):
                os.chmod(path, stat.S_IREAD | stat.S_IWRITE)
            raise

    def _clear_unfinished(self) -> None:
        """Remove what a writer cut off between linking a run's file into ``incoming`` and
        renaming it into place left there: a name it made while holding its copy's lock, so one
        whose lock is free has no writer."""

        folder = self.root / "incoming"
        for name in sorted(folder.iterdir()) if folder.is_dir() else []:
            blob = self.blob(name.name.partition(".")[0])
            try:
                with destination_lock(blob):
                    paths.unlink_one_name(name)
            except DirectoryTransactionError, FileNotFoundError, ValueError:
                continue

    def _blobs(self) -> list[Path]:
        folder = self.root / "blobs"
        return sorted(folder.glob("*/*")) if folder.is_dir() else []

    def _own_copies(self) -> list[tuple[Path, os.stat_result]]:
        found = []
        for blob in self._blobs():
            with suppress(FileNotFoundError):
                status = blob.stat()
                if status.st_nlink <= 1:
                    found.append((blob, status))
        return found

    def _last_placed(self) -> dict[str, str]:
        last: dict[str, str] = {}
        ledger = self.root / LEDGER_NAME
        if not ledger.is_file():
            return last
        for line in ledger.read_text(encoding="utf-8").splitlines():
            # A line an interrupted writer left unfinished is no record.
            with suppress(ValueError, KeyError):
                entry = json.loads(line)
                last[entry["sha256"]] = entry["at"]
        return last

    def _record(self, event: str, sha256: str, size: int, run: str, path: Path) -> None:
        line = json.dumps(
            {
                "at": datetime.now(UTC).isoformat(timespec="microseconds"),
                "event": event,
                "sha256": sha256,
                "size_bytes": size,
                "run": run,
                "path": str(path),
            },
            sort_keys=True,
        )
        ledger = self.root / LEDGER_NAME
        ledger.parent.mkdir(parents=True, exist_ok=True)
        with (
            destination_lock(ledger, wait_seconds=math.inf),
            ledger.open("a", encoding="utf-8") as stream,
        ):
            stream.write(line + "\n")

    def _count(self, outcome: str) -> str:
        self.counts[outcome] += 1
        return outcome


def _same_file(one: Path, other: Path) -> bool:
    try:
        return os.path.samefile(one, other)
    except OSError:
        return False


def _replace_with_link(blob: Path, path: Path) -> None:
    """Put a link to ``blob`` at ``path`` in one rename, so ``path`` is never missing or half
    made. The file ``path`` named goes when its last name does."""

    link = path.with_name(f".{path.name}.{uuid.uuid4().hex}.link")
    os.link(blob, link)
    try:
        os.replace(link, path)
    except OSError:
        paths.unlink_one_name(link)
        raise
