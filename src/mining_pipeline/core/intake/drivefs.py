"""Drive ids and shortcut targets from Google Drive for Desktop's metadata database, offline.

Drive for Desktop keeps one SQLite database per signed-in account
(``%LOCALAPPDATA%\\Google\\DriveFS\\<account>\\metadata_sqlite_db``) with every item it has seen:
``items`` (Drive id, title, folder flag, MIME type), ``stable_parents`` (the folder tree) and
``shortcut_details`` with ``stable_ids`` (a shortcut's target). The database is live and in WAL
mode, so it is read from a copy of the file together with its ``-wal`` and ``-shm`` files: the
WAL holds the recent changes, and reading the live file could see a half-written state.

A Drive-native shortcut shows on the mount as an empty ``.lnk`` file; its target's id is in
``shortcut_details`` even when the target was never browsed. A Google Sheet or Doc shows as a
small ``.gsheet``/``.gdoc`` stub whose Drive title has no such suffix.
"""

from __future__ import annotations

import os
import shutil
import sqlite3
import tempfile
import unicodedata
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

DATABASE_NAME = "metadata_sqlite_db"
_STUB_SUFFIXES = (".lnk", ".gdoc", ".gsheet", ".gslides", ".gform", ".gdraw", ".gmap", ".gsite")


def default_root() -> Path | None:
    base = os.environ.get("LOCALAPPDATA")
    return Path(base) / "Google" / "DriveFS" if base else None


def account_databases(root: Path | None = None) -> list[Path]:
    """The metadata database of every account Drive for Desktop holds, newest first."""

    root = root or default_root()
    if root is None or not root.is_dir():
        return []
    found = [path for path in root.glob(f"*/{DATABASE_NAME}") if path.is_file()]
    return sorted(found, key=lambda path: path.stat().st_mtime, reverse=True)


def _title(value: str) -> str:
    return unicodedata.normalize("NFC", value).strip().casefold()


@dataclass(frozen=True)
class DriveItem:
    stable_id: int
    id: str
    title: str
    mime_type: str
    is_folder: bool
    size: int | None


@dataclass(frozen=True)
class ShortcutTarget:
    id: str | None
    title: str | None
    mime_type: str


class DriveIndex:
    """Lookups over one opened copy of the database."""

    def __init__(self, connection: sqlite3.Connection):
        self._db = connection
        self._children: dict[int, list[DriveItem]] = {}

    def item(self, drive_id: str) -> DriveItem | None:
        row = self._db.execute(
            "SELECT stable_id, id, local_title, mime_type, is_folder, file_size FROM items "
            "WHERE id = ?",
            (drive_id,),
        ).fetchone()
        return (
            None
            if row is None
            else DriveItem(row[0], row[1], row[2] or "", row[3], bool(row[4]), row[5])
        )

    def children(self, stable_id: int) -> list[DriveItem]:
        if stable_id not in self._children:
            rows = self._db.execute(
                "SELECT i.stable_id, i.id, i.local_title, i.mime_type, i.is_folder, i.file_size "
                "FROM stable_parents p JOIN items i ON i.stable_id = p.item_stable_id "
                "WHERE p.parent_stable_id = ? AND i.trashed = 0",
                (stable_id,),
            ).fetchall()
            self._children[stable_id] = [
                DriveItem(row[0], row[1], row[2] or "", row[3], bool(row[4]), row[5])
                for row in rows
            ]
        return self._children[stable_id]

    def resolve(
        self, root_id: str, relative: PurePosixPath, *, size: int | None = None
    ) -> DriveItem | None:
        """The item at ``relative`` below the folder ``root_id``, matched title by title.

        Drive allows two items of one title in a folder; when the mount's file size does not
        tell them apart the path is unresolved rather than guessed.
        """

        current = self.item(root_id)
        parts = relative.parts
        for index, part in enumerate(parts):
            if current is None:
                return None
            last = index == len(parts) - 1
            wanted = _title(part)
            candidates = [
                child
                for child in self.children(current.stable_id)
                if child.is_folder != last and _title(child.title) == wanted
            ]
            if not candidates and last:
                stem = next((wanted[: -len(s)] for s in _STUB_SUFFIXES if wanted.endswith(s)), None)
                candidates = [
                    child
                    for child in self.children(current.stable_id)
                    if not child.is_folder and stem is not None and _title(child.title) == stem
                ]
            if len(candidates) > 1 and last and size is not None:
                candidates = [child for child in candidates if child.size == size] or candidates
            current = candidates[0] if len(candidates) == 1 else None
        return current

    def shortcut_target(self, item: DriveItem) -> ShortcutTarget | None:
        row = self._db.execute(
            "SELECT s.target_stable_id, s.target_mime_type, "
            "(SELECT cloud_id FROM stable_ids WHERE stable_id = s.target_stable_id), "
            "(SELECT local_title FROM items WHERE stable_id = s.target_stable_id) "
            "FROM shortcut_details s WHERE s.shortcut_stable_id = ?",
            (item.stable_id,),
        ).fetchone()
        return None if row is None else ShortcutTarget(id=row[2], title=row[3], mime_type=row[1])


@contextmanager
def opened_copy(database: Path, scratch: Path) -> Iterator[DriveIndex]:
    """Copy the database with its WAL and shared-memory files to ``scratch`` and open the copy.

    The copy is deleted afterwards; the live database is only ever read.
    """

    scratch.mkdir(parents=True, exist_ok=True)
    folder = Path(tempfile.mkdtemp(prefix="drivefs-", dir=scratch))
    try:
        for suffix in ("", "-wal", "-shm"):
            source = database.with_name(database.name + suffix)
            if source.is_file():
                shutil.copyfile(source, folder / source.name)
        connection = sqlite3.connect((folder / database.name).as_uri() + "?mode=ro", uri=True)
        try:
            yield DriveIndex(connection)
        finally:
            connection.close()
    finally:
        shutil.rmtree(folder, ignore_errors=True)


@contextmanager
def account_index(
    databases: list[Path], root_id: str, scratch: Path
) -> Iterator[DriveIndex | None]:
    """The opened copy of the account database that knows the folder ``root_id``, or None."""

    for database in databases:
        with opened_copy(database, scratch) as index:
            if index.item(root_id) is not None:
                yield index
                return
    yield None


def shortcut_targets_folder(mount_path: Path) -> Path:
    """Where the mount exposes shortcut targets by id: ``<drive>\\.shortcut-targets-by-id``."""

    return Path(mount_path.anchor) / ".shortcut-targets-by-id"
