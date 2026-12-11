"""Plan and carry out one pull of received files into a raw archive, add-only.

The plan inventories the source tree, gives every file a disposition (taken, or excluded with
its reason), proposes its archive path from the mapping's routes, and compares content with the
archive in both directions: a taken file whose bytes the archive already holds anywhere is not
filed again, and archive files below the routes' destinations that no source file matches are
listed, because a reorganised Drive tree can be a pruned subset rather than a superset.

Carrying the plan out never overwrites, moves or deletes anything in the archive. A destination
that already holds different bytes stops the pull before anything is written, unless the mapping
files such a changed file beside it under a dated name. Each file is first copied into a staging
folder, hashed as it streams and compared with the hash the plan took, and only then created in
the archive with an exclusive create; the manifest records every file.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import re
import time
from collections import Counter, defaultdict
from collections.abc import Callable, Collection, Iterable
from dataclasses import dataclass, field
from datetime import date
from functools import partial
from pathlib import Path, PurePosixPath, PureWindowsPath

from mining_pipeline.core.datasets import paths
from mining_pipeline.core.datasets.fingerprints import sha256_and_size
from mining_pipeline.core.intake import file_types
from mining_pipeline.core.intake.add_only import AddOnlyError, place
from mining_pipeline.core.intake.add_only import os_path as _os
from mining_pipeline.core.intake.drivefs import DriveIndex, shortcut_targets_folder
from mining_pipeline.core.intake.mapping import IntakeMapping, as_text, portable

MANIFEST_COLUMNS = (
    "drive_relative_path",
    "local_path",
    "size_bytes",
    "sha256",
    "drive_file_id",
    "classification",
    "action",
    "reason",
)
_CHUNK = 1 << 20


class IntakeError(RuntimeError):
    """The pull cannot be planned or carried out as declared."""


@dataclass(frozen=True)
class Retry:
    """Retry a read with a growing pause: the Drive mount stalls for about a minute at a time."""

    attempts: int = 6
    pause_s: float = 15.0
    sleep: Callable[[float], None] = time.sleep

    def __call__[T](self, action: Callable[[], T], label: str) -> T:
        for attempt in range(1, self.attempts + 1):
            try:
                return action()
            except OSError as error:
                if attempt == self.attempts:
                    raise IntakeError(f"{label}: {error}") from error
                self.sleep(self.pause_s * attempt)
        raise AssertionError("unreachable")


@dataclass(frozen=True)
class Listed:
    relative: PurePosixPath
    size: int
    mtime: float


def _scan(folder: Path) -> list[tuple[str, bool, int, float]]:
    with os.scandir(_os(folder)) as entries:
        found = []
        for entry in entries:
            info = entry.stat(follow_symlinks=False)
            found.append(
                (entry.name, entry.is_dir(follow_symlinks=False), info.st_size, info.st_mtime)
            )
        return found


def inventory(
    root: Path, mapping: IntakeMapping, retry: Retry
) -> tuple[list[Listed], list[tuple[PurePosixPath, str]]]:
    """Every file below ``root``, and the folders a skip pattern kept the walk out of.

    A folder that cannot be listed stops the plan: a partial inventory would report files as
    absent from the source that were only unreadable.
    """

    if not _os(root).is_dir():
        raise IntakeError(f"source folder not found: {root}")
    files: list[Listed] = []
    skipped: list[tuple[PurePosixPath, str]] = []
    pending = [PurePosixPath()]
    while pending:
        folder = pending.pop()
        location = root.joinpath(*folder.parts)
        for name, is_dir, size, mtime in retry(partial(_scan, location), f"cannot list {location}"):
            relative = folder / name
            if not is_dir:
                files.append(Listed(relative, size, mtime))
            elif pattern := mapping.skips(name):
                skipped.append((relative, pattern))
            else:
                pending.append(relative)
    files.sort(key=lambda item: item.relative.as_posix().casefold())
    return files, sorted(skipped)


@dataclass
class Row:
    """One file of the source tree and what the pull does with it."""

    relative: PurePosixPath
    size: int
    mtime: float
    classification: str
    reason: str
    take: bool = False
    destination: PurePosixPath | None = None
    hash: bool = False
    archive_copy: bool = False
    sha256: str = ""
    drive_id: str = ""
    action: str = "skipped"
    #: The dataset (a shapefile, a GeoPackage with its WAL, a file geodatabase) it belongs to.
    dataset: PurePosixPath | None = None
    state: str = ""
    held: list[str] = field(default_factory=list)
    #: Its destination holds other bytes while its own bytes are held elsewhere. Held, it writes
    #: nothing; it can never be filed at that destination.
    destination_taken: bool = False
    #: Excluded by its name alone (a shortcut, a PDF): no dataset or rule can take it.
    by_name: bool = False
    #: Where the bytes are read when not at ``relative`` below the source root: the export of a
    #: Google-native file, which has no bytes on the mount.
    source: Path | None = None

    def location(self, root: Path) -> Path:
        return self.source or root.joinpath(*self.relative.parts)


@dataclass(frozen=True)
class Shortcut:
    path: str
    target_id: str | None
    target_title: str | None
    target_mime_type: str | None
    readable_at: str | None


@dataclass
class PullPlan:
    mapping: IntakeMapping
    source_root: Path
    rows: list[Row]
    skipped_folders: list[tuple[PurePosixPath, str]]
    archive_only: list[dict[str, object]]
    shortcuts: list[Shortcut]
    drive_ids: dict[str, int] | None
    retry: Retry

    @property
    def blocking(self) -> list[Row]:
        """Rows that stop the pull: a destination holding other bytes, or a refused file."""

        return [row for row in self.rows if row.action in ("collision", "refused")]

    @property
    def to_pull(self) -> list[Row]:
        return [row for row in self.rows if row.action == "would-pull"]


class _Archive:
    """The archive's files by size and by name, hashed only when a size matches."""

    def __init__(self, root: Path):
        if not _os(root).is_dir():
            raise IntakeError(f"archive folder not found: {root}")
        self.root = root
        self.by_size: dict[int, list[Path]] = defaultdict(list)
        self.by_name: dict[str, list[Path]] = defaultdict(list)
        for path in paths.iter_file_paths(root):
            self.by_size[_os(path).stat().st_size].append(path)
            self.by_name[path.name.casefold()].append(path)
        self._hashes: dict[Path, str] = {}

    def sha256(self, path: Path) -> str:
        if path not in self._hashes:
            self._hashes[path] = sha256_and_size(path, resolve=False)[0]
        return self._hashes[path]

    def holding(self, size: int, sha256: str) -> list[Path]:
        return [path for path in self.by_size.get(size, ()) if self.sha256(path) == sha256]

    def relative(self, path: Path) -> str:
        return path.relative_to(self.root).as_posix()


def _disposition(row: Row, mapping: IntakeMapping) -> None:
    route = mapping.route(row.relative)
    if route is None:
        row.classification = "unrouted"
        row.reason = f"no route declares where files below {row.relative.parts[0]!r} go"
        return
    rule = mapping.disposition(row.relative)
    row.classification, row.reason, row.hash = rule.classification, rule.reason, rule.hash
    if route.archive_copies:
        row.archive_copy = rule.take
        row.hash = row.hash or rule.take
        row.classification = "archive-copy"
        row.reason = f"in the archive folder {as_text(route.source_path)!r}; {rule.reason}"
        return
    row.take = rule.take
    row.destination = mapping.destination(row.relative, route)


def _first_pass(listed: Listed, mapping: IntakeMapping) -> Row:
    """Dispositions that need only the name: shortcuts, excluded types, then the mapping."""

    row = Row(listed.relative, listed.size, listed.mtime, "", "")
    name = listed.relative.name
    if file_types.is_shortcut(name, listed.size):
        row.classification, row.reason = "drive-shortcut", "Drive shortcut (an empty link file)"
        row.by_name = True
    elif kind := file_types.excluded_kind(name):
        row.classification, row.reason = "excluded-type", kind
        row.by_name = True
    elif listed.size == 0:
        # Any other empty file would otherwise read as "held" beside every empty archive file.
        row.classification, row.reason = "excluded-type", "empty file: it holds no data"
        row.by_name = True
    else:
        _disposition(row, mapping)
    return row


def _content_checks(rows: Iterable[Row], root: Path, retry: Retry) -> None:
    """Exclude rasters that are pictures and zips that hold only excluded kinds of file."""

    for row in rows:
        sidecar = row.dataset is not None and row.dataset != row.relative
        if not (row.take or row.archive_copy) or sidecar:
            continue
        suffix = file_types.compound_suffix(row.relative.name)
        source = row.location(root)
        if suffix in file_types.RASTER_SUFFIXES:
            picture, evidence = retry(
                partial(file_types.raster_picture, _os(source)), f"cannot read {source}"
            )
        elif suffix in file_types.ARCHIVE_SUFFIXES + file_types.UNLISTABLE_ARCHIVES:
            picture, evidence = retry(
                partial(file_types.archive_members, _os(source), row.relative.name),
                f"cannot read {source}",
            )
        else:
            continue
        if picture is None:
            row.take = row.archive_copy = False
            row.classification, row.reason = "review", f"{evidence}; not taken until reviewed"
        elif picture:
            row.take = row.archive_copy = False
            row.classification, row.reason = "excluded-type", evidence
        else:
            row.reason = f"{row.reason} ({evidence})"


def _follow_datasets(rows: list[Row]) -> None:
    """Give each sidecar its primary file's disposition, so a dataset moves as one."""

    by_path = {row.relative: row for row in rows}
    members = file_types.dataset_groups(by_path)
    primaries = set(members.values())
    for path, primary in members.items():
        row = by_path[path]
        row.dataset = primary
        lead = by_path.get(primary)
        if lead is None or row.by_name or lead.by_name:
            continue
        row.take, row.archive_copy, row.hash = lead.take, lead.archive_copy, lead.hash
        row.classification = lead.classification
        row.reason = f"part of the dataset {primary.name}: {lead.reason}"
        if lead.destination is not None:
            row.destination = lead.destination.parent / path.name
    for row in rows:
        if row.dataset is None and row.relative in primaries:
            row.dataset = row.relative


def _drive_identities(
    rows: list[Row], plan_root: Path, mapping: IntakeMapping, index: DriveIndex | None
) -> tuple[dict[str, int] | None, list[Shortcut]]:
    shortcuts: list[Shortcut] = []
    root_id = mapping.source.drive_folder_id
    if index is None or not root_id:
        for row in rows:
            if row.classification == "drive-shortcut":
                row.reason += "; its target is not resolved (no Drive metadata database)"
                shortcuts.append(Shortcut(row.relative.as_posix(), None, None, None, None))
        return None, shortcuts
    if index.item(root_id) is None:
        raise IntakeError(f"the Drive metadata database does not know the folder {root_id}")
    counts: Counter[str] = Counter()
    for row in rows:
        item = index.resolve(root_id, row.relative, size=row.size)
        counts["resolved" if item else "unresolved"] += 1
        if item is not None:
            row.drive_id = item.id
        if row.classification != "drive-shortcut":
            continue
        target = index.shortcut_target(item) if item is not None else None
        readable = None
        if target is not None and target.id:
            folder = shortcut_targets_folder(plan_root) / target.id
            readable = str(folder) if _os(folder).exists() else None
            row.reason = (
                f"Drive shortcut to {target.title or 'an item'} ({target.id}, {target.mime_type})"
                + (
                    f"; the target is readable at {readable}: pull it with its own mapping"
                    if readable
                    else "; the target is not readable through the mount"
                )
            )
        else:
            row.reason += "; its target is not in the Drive metadata database"
        shortcuts.append(
            Shortcut(
                row.relative.as_posix(),
                target.id if target else None,
                target.title if target else None,
                target.mime_type if target else None,
                readable,
            )
        )
    return dict(counts), shortcuts


def dated_name(path: PurePosixPath, day: date) -> PurePosixPath:
    """``path`` with `` (<day>)`` before its suffix: ``x (2026-11-11).xlsx``.

    The suffix is the file type (``.tif.aux.xml`` whole, an export's ``.gsheet.xlsx`` whole);
    a name whose last dot is part of a number (``143.4-152.4m``) takes the date at its end.
    """

    name = path.name
    suffix = file_types.compound_suffix(name)
    if not re.fullmatch(r"(\.[a-z][a-z0-9]{0,4})+", suffix):
        suffix = ""
    stem = name[: len(name) - len(suffix)]
    inner = PurePosixPath(stem).suffix.casefold()
    if suffix and inner in file_types.GOOGLE_NATIVE_SUFFIXES:
        stem = stem[: len(stem) - len(inner)]
    return path.with_name(f"{stem} ({day.isoformat()}){name[len(stem) :]}")


def _same_bytes(target: Path, row: Row) -> bool | None:
    """Whether ``target`` holds the row's bytes; None when nothing is there."""

    if not _os(target).exists():
        return None
    return (
        _os(target).stat().st_size == row.size
        and sha256_and_size(target, resolve=False)[0] == row.sha256
    )


def _collide(row: Row, mapping: IntakeMapping) -> None:
    """Stop the pull at a file that would be filed where other bytes already lie."""

    row.state = "collision"
    row.reason += "; DESTINATION HOLDS DIFFERENT BYTES: the pull stops"
    if row.dataset is not None and mapping.changed_files == "dated-version":
        row.reason += " (a dataset's files are not given dated names one by one)"


def _destination_states(
    takes: list[Row], mapping: IntakeMapping, archive: _Archive, today: date
) -> None:
    for row in takes:
        assert row.destination is not None
        held = archive.holding(row.size, row.sha256)
        row.held = [archive.relative(path) for path in held]
        same = _same_bytes(mapping.archive.root.joinpath(*row.destination.parts), row)
        if same:
            row.state = "at-destination"
        elif same is None:
            row.state = "held" if held else "new"
        elif held:
            # Nothing would be written, so the different file under its name is only noted.
            row.state = "held"
            row.destination_taken = True
            row.reason += "; its destination holds other bytes under this name"
        elif mapping.changed_files == "dated-version" and row.dataset is None:
            original = row.destination.name
            row.destination = dated_name(row.destination, today)
            again = _same_bytes(mapping.archive.root.joinpath(*row.destination.parts), row)
            row.state = {None: "new", True: "at-destination", False: "collision"}[again]
            row.reason += (
                f"; {original} holds other bytes, so this version is filed as "
                f"{row.destination.name}"
            )
            if again is False:
                row.reason += ", WHICH ALSO HOLDS DIFFERENT BYTES: the pull stops"
        else:
            _collide(row, mapping)
    by_destination: dict[tuple[str, ...], list[Row]] = defaultdict(list)
    for row in takes:
        assert row.destination is not None
        by_destination[tuple(part.casefold() for part in row.destination.parts)].append(row)
    for group in by_destination.values():
        if len(group) < 2:
            continue
        if len({row.sha256 for row in group}) == 1:
            for row in group[1:]:
                row.state = "duplicate"
                row.reason += f"; identical to {group[0].relative.as_posix()}, same destination"
        else:
            for row in group:
                row.state = "collision"
                row.reason += "; several source files with different bytes map to this destination"


def _datasets_whole(takes: list[Row], mapping: IntakeMapping) -> None:
    """A dataset with any new file is filed whole; one whose files are all held is not.

    Filing it whole files its held files too. One whose destination holds other bytes cannot be
    filed there, so it stops the pull in the plan; left as new, the copy would write the
    dataset's other files and then fail on this one.
    """

    datasets: dict[PurePosixPath, list[Row]] = defaultdict(list)
    for row in takes:
        if row.dataset is not None:
            datasets[row.dataset].append(row)
    for members in datasets.values():
        if not any(row.state == "new" for row in members):
            continue
        for row in members:
            if row.state != "held":
                continue
            if row.destination_taken:
                row.reason += "; its dataset has a new file and is filed whole"
                _collide(row, mapping)
            else:
                row.state = "new"
                row.reason += (
                    f"; its bytes are also held at {row.held[0]}; filed so the dataset stays whole"
                )


def _duplicates_in_pull(takes: list[Row]) -> None:
    """A file or dataset whose bytes another one of this pull already brings is not filed twice."""

    units: dict[PurePosixPath, list[Row]] = defaultdict(list)
    for row in takes:
        units[row.dataset or row.relative].append(row)
    seen: dict[tuple, list[Row]] = {}
    for key in sorted(units, key=lambda path: path.as_posix().casefold()):
        members = units[key]
        if any(row.state != "new" for row in members):
            continue
        digest = tuple(
            sorted((file_types.compound_suffix(row.relative.name), row.sha256) for row in members)
        )
        if digest in seen:
            first = seen[digest][0]
            for row in members:
                row.state = "duplicate"
                row.reason += (
                    f"; identical (sha256) to {first.relative.as_posix()} in this pull, filed as "
                    f"{as_text(first.destination or PurePosixPath())}"
                )
        else:
            seen[digest] = members


def _refuse_registered(
    takes: list[Row], archive: _Archive, registered_names: Collection[str]
) -> None:
    """Inputs resolve by file name: a second, different file of a registered name is refused.

    The name judged is the one the file is filed under. A changed file filed under a dated name
    leaves the registered name to the one file that had it, so it is filed, and its reason says
    that the input still reads the earlier version.
    """

    registered = {name.casefold() for name in registered_names}
    for row in takes:
        if row.state != "new":
            continue
        assert row.destination is not None
        received, filed = row.relative.name.casefold(), row.destination.name.casefold()
        others = archive.by_name.get(filed, [])
        if others and filed in registered:
            row.state = "refused"
            row.reason += (
                "; a registered input resolves by this file name and "
                f"{archive.relative(others[0])} already holds different bytes under it, so "
                "filing this would make the input ambiguous"
            )
            continue
        if others:
            row.reason += (
                f"; a different file of this name is held at {archive.relative(others[0])}"
            )
        earlier = archive.by_name.get(received, [])
        if filed != received and received in registered and earlier:
            row.reason += (
                f"; a registered input resolves by the name {row.relative.name} and keeps "
                f"resolving to the version already held at {archive.relative(earlier[0])}: point "
                "the register at this version by hand for a run to read it"
            )


def _actions(rows: list[Row]) -> None:
    for row in rows:
        if row.archive_copy or not row.take:
            row.action = "skipped"
            continue
        row.action = {
            "new": "would-pull",
            "held": "held",
            "at-destination": "held",
            "duplicate": "duplicate",
            "collision": "collision",
            "refused": "refused",
        }[row.state]
        if row.state == "held":
            more = f" (and {len(row.held) - 1} more)" if len(row.held) > 1 else ""
            row.reason += f"; already held: identical (sha256) to {row.held[0]}{more}"
        elif row.state == "at-destination":
            row.reason += "; already at its destination with the same bytes"


def _archive_copies(rows: list[Row], archive: _Archive) -> None:
    live: dict[str, Row] = {row.sha256: row for row in rows if row.sha256 and not row.archive_copy}
    for row in rows:
        if not row.archive_copy:
            continue
        if twin := live.get(row.sha256):
            row.reason += f"; identical (sha256) to the live file {twin.relative.as_posix()}"
        elif held := archive.holding(row.size, row.sha256):
            row.reason += f"; identical (sha256) to {archive.relative(held[0])}, already held"
        else:
            row.reason += (
                "; no live or held twin: a version kept only in the archive folder; review"
            )


def _by_archive_path(item: dict[str, object]) -> str:
    return str(item["archive_path"]).casefold()


def _archive_only(
    rows: list[Row], plan_root: Path, mapping: IntakeMapping, archive: _Archive, retry: Retry
) -> list[dict[str, object]]:
    """Archive files below the routes' destinations that no source file matches by content."""

    prefixes = [
        tuple(part.casefold() for part in portable(route.destination).parts)
        for route in mapping.routes
        if route.destination is not None
    ]
    source_by_size: dict[int, list[Row]] = defaultdict(list)
    for row in rows:
        source_by_size[row.size].append(row)
    root = mapping.archive.root
    found: list[dict[str, object]] = []
    for size, files in sorted(archive.by_size.items()):
        for path in files:
            try:
                relative = path.relative_to(root)
            except ValueError:
                continue
            key = tuple(part.casefold() for part in relative.parts)
            if not any(key[: len(prefix)] == prefix for prefix in prefixes):
                continue
            candidates = source_by_size.get(size, [])
            if candidates:
                digest = archive.sha256(path)
                for row in candidates:
                    if not row.sha256:
                        source = row.location(plan_root)
                        row.sha256 = retry(
                            lambda s=source: sha256_and_size(s, resolve=False)[0],
                            f"cannot read {source}",
                        )
                if any(row.sha256 == digest for row in candidates):
                    continue
            found.append(
                {
                    "archive_path": relative.as_posix(),
                    "size_bytes": size,
                    "sha256": archive.sha256(path) if candidates else "",
                }
            )
    found.sort(key=_by_archive_path)
    return found


def _exports(
    rows: list[Row], exports: Path, mapping: IntakeMapping, retry: Retry
) -> list[tuple[Row, Row]]:
    """Rows for Google-native files exported by hand, each paired with the stub it replaces.

    ``exports`` is laid out as the source tree, each export named as its stub with the export's
    own suffix (``Sheets/register.gsheet.xlsx`` for ``Sheets/register.gsheet``), and is read
    and filed as if it lay beside the stub.
    """

    stubs = {
        row.relative: row
        for row in rows
        if PurePosixPath(row.relative.name.casefold()).suffix in file_types.GOOGLE_NATIVE_SUFFIXES
    }
    paired = []
    for listed in inventory(exports, mapping, retry)[0]:
        stub = stubs.get(listed.relative.with_suffix(""))
        if stub is None:
            raise IntakeError(
                f"the export {listed.relative.as_posix()} names no Google-native file of the "
                "source: name it as its stub with the export's suffix"
            )
        row = _first_pass(listed, mapping)
        row.source = exports.joinpath(*listed.relative.parts)
        paired.append((row, stub))
    return paired


def plan_pull(
    mapping: IntakeMapping,
    source_root: Path | None = None,
    *,
    drive_index: DriveIndex | None = None,
    registered_names: Collection[str] = (),
    retry: Retry | None = None,
    exports: Path | None = None,
    today: date | None = None,
) -> PullPlan:
    """Inventory, classify and compare; nothing is written anywhere.

    ``exports`` holds Google-native files exported by hand (:func:`_exports`); ``today`` dates
    the name of a changed file the mapping files beside its earlier version.
    """

    retry = retry or Retry()
    root = Path(source_root or mapping.source.root or "")
    if not str(root) or root == Path():
        raise IntakeError("name the source folder in the mapping or on the command line")
    listed, skipped = inventory(root, mapping, retry)
    rows = [_first_pass(item, mapping) for item in listed]
    exported = _exports(rows, exports, mapping, retry) if exports is not None else []
    drive_ids, shortcuts = _drive_identities(rows, root, mapping, drive_index)
    for row, stub in exported:
        row.drive_id = stub.drive_id
        kind = PurePosixPath(stub.relative.name).suffix
        row.reason = (
            f"Google-native {kind} {stub.drive_id or '(Drive id not resolved)'} exported by hand "
            f"as {file_types.compound_suffix(row.relative.name)}; {row.reason}"
        )
        stub.reason += f"; exported by hand and taken as {row.relative.name}"
    rows = sorted(
        [*rows, *(row for row, _ in exported)],
        key=lambda row: row.relative.as_posix().casefold(),
    )
    _follow_datasets(rows)
    _content_checks(rows, root, retry)
    _follow_datasets(rows)
    for row in rows:
        if row.take or row.archive_copy or row.hash:
            source = row.location(root)
            digest, size = retry(
                lambda s=source: sha256_and_size(s, resolve=False), f"cannot read {source}"
            )
            if size != row.size:
                raise IntakeError(
                    f"{source} changed while it was read ({row.size} -> {size} bytes)"
                )
            row.sha256 = digest
    archive = _Archive(mapping.archive.search_root)
    takes = [row for row in rows if row.take]
    _destination_states(takes, mapping, archive, today or date.today())
    _datasets_whole(takes, mapping)
    _duplicates_in_pull(takes)
    _refuse_registered(takes, archive, registered_names)
    _actions(rows)
    _archive_copies(rows, archive)
    archive_only = _archive_only(rows, root, mapping, archive, retry)
    return PullPlan(mapping, root, rows, skipped, archive_only, shortcuts, drive_ids, retry)


def _windows(prefix: str, relative: PurePosixPath | None) -> str:
    if relative is None:
        return ""
    parts = [*portable(prefix).parts, *relative.parts]
    return str(PureWindowsPath(*parts)) if parts else ""


def manifest_rows(plan: PullPlan) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = [
        {
            "drive_relative_path": _windows(plan.mapping.source.drive_path, folder),
            "local_path": "",
            "size_bytes": "",
            "sha256": "",
            "drive_file_id": "",
            "classification": "skipped-folder",
            "action": "skipped",
            "reason": f"folder name matches the skip pattern {pattern!r}; listed, never entered",
        }
        for folder, pattern in plan.skipped_folders
    ]
    for row in plan.rows:
        filed = row.action in ("pulled", "would-pull") or row.state == "at-destination"
        rows.append(
            {
                "drive_relative_path": _windows(plan.mapping.source.drive_path, row.relative),
                "local_path": _windows("", row.destination) if filed else "",
                "size_bytes": row.size,
                "sha256": row.sha256,
                "drive_file_id": row.drive_id,
                "classification": row.classification,
                "action": row.action,
                "reason": row.reason,
            }
        )
    return rows


def _csv_text(rows: list[dict[str, object]], columns: Iterable[str]) -> str:
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=list(columns), lineterminator="\r\n")
    writer.writeheader()
    writer.writerows(rows)
    return buffer.getvalue()


def summary(plan: PullPlan) -> dict[str, object]:
    actions: dict[str, dict[str, int]] = defaultdict(lambda: {"files": 0, "bytes": 0})
    classes: Counter[str] = Counter()
    for row in plan.rows:
        actions[row.action]["files"] += 1
        actions[row.action]["bytes"] += row.size
        classes[row.classification] += 1
    exported = {row.relative.with_suffix(""): row.relative.name for row in plan.rows if row.source}
    stubs = [
        {
            "path": row.relative.as_posix(),
            "drive_id": row.drive_id or None,
            "exported_as": exported.get(row.relative),
        }
        for row in plan.rows
        if row.relative.suffix.casefold() in file_types.GOOGLE_NATIVE_SUFFIXES
    ]
    return {
        "label": plan.mapping.label,
        "source_root": str(plan.source_root),
        "archive_root": str(plan.mapping.archive.root),
        "files": len(plan.rows),
        "bytes": sum(row.size for row in plan.rows),
        "by_action": dict(sorted(actions.items())),
        "by_classification": dict(sorted(classes.items())),
        "skipped_folders": [folder.as_posix() for folder, _ in plan.skipped_folders],
        "blocking": [
            {"path": row.relative.as_posix(), "action": row.action, "reason": row.reason}
            for row in plan.blocking
        ],
        "shortcuts": [vars(item) for item in plan.shortcuts],
        "google_native_stubs": stubs,
        "archive_only_files": len(plan.archive_only),
        "drive_ids": plan.drive_ids,
    }


def write_plan(plan: PullPlan, output: Path, *, today: date) -> dict[str, Path]:
    """The plan, the archive-only listing and the summary, in a work folder outside the archive."""

    stamp = f"{today.isoformat()}_{plan.mapping.label}"
    output.mkdir(parents=True, exist_ok=True)
    written = {
        "plan": output / f"PULL_PLAN_{stamp}.csv",
        "archive_only": output / f"ARCHIVE_ONLY_{stamp}.csv",
        "summary": output / f"Intake_Summary_{stamp}.json",
    }
    written["plan"].write_text(
        _csv_text(manifest_rows(plan), MANIFEST_COLUMNS), encoding="utf-8-sig", newline=""
    )
    written["archive_only"].write_text(
        _csv_text(plan.archive_only, ("archive_path", "size_bytes", "sha256")),
        encoding="utf-8-sig",
        newline="",
    )
    written["summary"].write_text(
        json.dumps(summary(plan), ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return written


def refuse_inside_archive(folder: Path, mapping: IntakeMapping) -> None:
    """Work files and staging never go into the archive."""

    resolved = Path(os.path.abspath(folder))
    for root in {mapping.archive.root, mapping.archive.search_root}:
        if resolved.is_relative_to(Path(os.path.abspath(root))):
            raise IntakeError(f"the work folder {folder} lies inside the archive {root}")


def _stage(source: Path, staged: Path, row: Row, retry: Retry) -> None:
    """Copy into staging while hashing; the bytes must be those the plan hashed."""

    def copy() -> str:
        _os(staged.parent).mkdir(parents=True, exist_ok=True)
        digest = hashlib.sha256()
        size = 0
        with _os(source).open("rb") as reader, _os(staged).open("wb") as writer:
            for chunk in iter(lambda: reader.read(_CHUNK), b""):
                digest.update(chunk)
                writer.write(chunk)
                size += len(chunk)
        # Fewer bytes than listed is how a stalled mount ends a read, so it is retried; any
        # other difference is a changed file and stops the pull below.
        if size < row.size:
            raise OSError(f"short read: {size} of {row.size} bytes")
        return digest.hexdigest()

    if retry(copy, f"cannot copy {source}") != row.sha256:
        raise IntakeError(f"{source} changed since the plan hashed it")


def carry_out(plan: PullPlan, staging: Path, *, today: date) -> Path | None:
    """Copy every planned file add-only and write the manifest into the archive.

    Returns the manifest's path, or None when the plan has nothing to pull. When a copy fails,
    the files already pulled stay, the rest are recorded as not pulled, and the error is raised
    after the manifest is written.
    """

    mapping = plan.mapping
    if plan.blocking:
        raise IntakeError(
            f"{len(plan.blocking)} file(s) would overwrite or confuse archive files; nothing "
            "was written: " + "; ".join(row.relative.as_posix() for row in plan.blocking[:5])
        )
    refuse_inside_archive(staging, mapping)
    pending = plan.to_pull
    if not pending:
        return None
    folder = mapping.archive.root.joinpath(*portable(mapping.archive.manifest_folder).parts)
    stem = f"PULL_MANIFEST_{today.isoformat()}_{mapping.label}"
    manifest = folder / f"{stem}.csv"
    # A second pull of one label on one day gets the next free name; no manifest is replaced.
    for number in range(2, 1000):
        if not _os(manifest).exists():
            break
        manifest = folder / f"{stem}_{number}.csv"
    failure: Exception | None = None
    for position, row in enumerate(pending):
        assert row.destination is not None
        try:
            staged = staging.joinpath(*row.relative.parts)
            _stage(row.location(plan.source_root), staged, row, plan.retry)
            target = mapping.archive.root.joinpath(*row.destination.parts)
            place(staged, target, sha256=row.sha256, size=row.size, mtime=row.mtime)
            row.action = "pulled"
        except (OSError, IntakeError, AddOnlyError) as error:
            failure = error
            for rest in pending[position:]:
                rest.action = "not-pulled"
                rest.reason += f"; the pull stopped here: {error}"
            break
    if any(row.action == "pulled" for row in pending):
        _os(folder).mkdir(parents=True, exist_ok=True)
        with _os(manifest).open("x", encoding="utf-8-sig", newline="") as stream:
            stream.write(_csv_text(manifest_rows(plan), MANIFEST_COLUMNS))
    if failure is not None:
        raise IntakeError(f"the pull stopped: {failure}") from failure
    return manifest
