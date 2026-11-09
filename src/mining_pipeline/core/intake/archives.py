"""Delivered archives extracted beside themselves, add-only.

A contractor sends a delivery as ``.rar`` or ``.zip`` archives. Each archive's members are
listed and checked before anything is written: a member path that is absolute, names a drive
or an alternate data stream, climbs out with ``..`` or is a link refuses the archive, and so
does any of its top-level entries already existing beside it, unless every member is already
there with the archive's size (it was extracted before). Extraction then creates new files
only, and the archive itself is kept.

The standard library reads zip. RAR is read by bsdtar (libarchive), which Windows ships as
``C:\\Windows\\System32\\tar.exe``; Git for Windows puts a GNU tar earlier on the PATH that
cannot read RAR, so the system one is named by its full path.
"""

from __future__ import annotations

import os
import re
import shutil
import stat
import subprocess
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

ARCHIVE_SUFFIXES = (".zip", ".rar")
PENDING = "pending"
EXTRACTED = "extracted"
REFUSED = "refused"

Runner = Callable[..., subprocess.CompletedProcess]


class ArchiveError(RuntimeError):
    """An archive could not be listed or extracted without touching what lies beside it."""


@dataclass(frozen=True)
class Member:
    #: The member's path inside the archive, with forward slashes.
    name: str
    size: int
    directory: bool = False
    link: bool = False

    @property
    def parts(self) -> tuple[str, ...]:
        return tuple(
            part for part in self.name.replace("\\", "/").split("/") if part not in ("", ".")
        )


@dataclass(frozen=True)
class ArchivePlan:
    archive: Path
    members: tuple[Member, ...]
    status: str
    reason: str

    @property
    def targets(self) -> tuple[Path, ...]:
        """The archive's top-level entries, beside the archive."""

        tops = sorted({member.parts[0] for member in self.members if member.parts})
        return tuple(self.archive.parent / top for top in tops)

    def holds(self, path: Path) -> bool:
        """Whether ``path`` lies under one of the archive's top-level entries."""

        return any(Path(path).is_relative_to(target) for target in self.targets)

    def record(self) -> dict[str, object]:
        return {
            "archive": str(self.archive),
            "status": self.status,
            "reason": self.reason,
            "members": len(self.members),
            "targets": [target.name for target in self.targets],
        }


def find_archives(folder: Path) -> tuple[Path, ...]:
    return tuple(
        sorted(
            path
            for path in Path(folder).rglob("*")
            if path.is_file() and path.suffix.casefold() in ARCHIVE_SUFFIXES
        )
    )


def system_tar() -> Path | None:
    """bsdtar, which reads RAR: Windows' own ``tar.exe``, or ``bsdtar`` elsewhere."""

    if os.name == "nt":
        path = Path(os.environ.get("SYSTEMROOT", r"C:\Windows")) / "System32" / "tar.exe"
        return path if path.is_file() else None
    found = shutil.which("bsdtar")
    return Path(found) if found else None


def unsafe_member(member: Member) -> str | None:
    """Why extracting ``member`` could write outside its archive's folder, or None."""

    text = member.name.replace("\\", "/")
    if member.link:
        return "is a link"
    if text.startswith("/") or re.match(r"[A-Za-z]:", text):
        return "is an absolute path"
    if ":" in text:
        return "names a drive or an alternate data stream"
    parts = [part for part in text.split("/") if part not in ("", ".")]
    if ".." in parts:
        return "climbs out with '..'"
    if not parts:
        return "has no name"
    return None


def list_members(
    archive: Path, *, tar: Path | None = None, run: Runner = subprocess.run
) -> tuple[Member, ...]:
    archive = Path(archive)
    if archive.suffix.casefold() == ".zip":
        try:
            with zipfile.ZipFile(archive) as bundle:
                return tuple(
                    Member(
                        name=info.filename.rstrip("/"),
                        size=info.file_size,
                        directory=info.is_dir(),
                        link=stat.S_ISLNK(info.external_attr >> 16),
                    )
                    for info in bundle.infolist()
                )
        except (zipfile.BadZipFile, OSError) as error:
            raise ArchiveError(f"{archive.name} cannot be read as a zip: {error}") from error
    tar = tar or system_tar()
    if tar is None:
        raise ArchiveError(
            f"{archive.name}: a .rar archive is read by bsdtar (Windows' "
            r"C:\Windows\System32\tar.exe), which was not found"
        )
    listed = run(
        [str(tar), "-tvf", str(archive)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if listed.returncode:
        raise ArchiveError(f"{archive.name}: tar could not list it: {listed.stderr.strip()}")
    return tuple(_listed_member(line) for line in listed.stdout.splitlines() if line.strip())


def _listed_member(line: str) -> Member:
    """One line of ``tar -tv``: mode, links, owner, group, size, month, day, time, name."""

    fields = line.split(None, 8)
    if len(fields) != 9 or not fields[4].isdigit():
        raise ArchiveError(f"tar listed a member in an unexpected form: {line!r}")
    mode = fields[0]
    return Member(
        name=fields[8].rstrip("/"),
        size=int(fields[4]),
        directory=mode.startswith("d"),
        link=mode.startswith(("l", "h")),
    )


def _repeated(members: tuple[Member, ...]) -> str | None:
    """The first file member held twice, its names compared as Windows does (in any case)."""

    seen: set[str] = set()
    for member in members:
        key = "/".join(member.parts).casefold()
        if not member.directory and key in seen:
            return member.name
        seen.add(key)
    return None


def _target(archive: Path, member: Member) -> Path:
    return archive.parent.joinpath(*member.parts)


def _misplaced(archive: Path, members: tuple[Member, ...]) -> list[str]:
    """Members not beside the archive as it holds them: missing, or another size."""

    misplaced = []
    for member in members:
        target = _target(archive, member)
        present = target.is_dir() if member.directory else target.is_file()
        if not present or (not member.directory and target.stat().st_size != member.size):
            misplaced.append(member.name)
    return misplaced


def plan_archive(
    archive: Path, *, tar: Path | None = None, run: Runner = subprocess.run
) -> ArchivePlan:
    """What extracting ``archive`` beside itself would do, without writing anything."""

    archive = Path(archive)
    members = list_members(archive, tar=tar, run=run)
    for member in members:
        reason = unsafe_member(member)
        if reason:
            return ArchivePlan(archive, members, REFUSED, f"member {member.name!r} {reason}")
    if not members:
        return ArchivePlan(archive, members, REFUSED, "the archive holds nothing")
    repeated = _repeated(members)
    if repeated:
        return ArchivePlan(archive, members, REFUSED, f"member {repeated!r} is listed twice")
    plan = ArchivePlan(archive, members, PENDING, "")
    present = [target.name for target in plan.targets if os.path.lexists(target)]
    files = sum(not member.directory for member in members)
    if not present:
        names = ", ".join(target.name for target in plan.targets)
        return ArchivePlan(archive, members, PENDING, f"would extract {files} files into {names}")
    misplaced = _misplaced(archive, members)
    if not misplaced:
        return ArchivePlan(
            archive, members, EXTRACTED, "every member is beside the archive with its size"
        )
    return ArchivePlan(
        archive,
        members,
        REFUSED,
        f"{', '.join(present)} already exist beside the archive but {len(misplaced)} of its "
        f"{len(members)} members are missing or of another size there (first: "
        f"{misplaced[0]}); nothing is extracted over them",
    )


def plan_archives(
    folder: Path, *, tar: Path | None = None, run: Runner = subprocess.run
) -> list[ArchivePlan]:
    """A plan for every archive under ``folder``; one that cannot be listed is refused."""

    plans = []
    for archive in find_archives(folder):
        try:
            plans.append(plan_archive(archive, tar=tar, run=run))
        except ArchiveError as error:
            plans.append(ArchivePlan(archive, (), REFUSED, str(error)))
    return plans


def extract(plan: ArchivePlan, *, tar: Path | None = None, run: Runner = subprocess.run) -> None:
    """Extract a pending archive beside itself, creating new files only."""

    archive = plan.archive
    if plan.status != PENDING:
        raise ArchiveError(f"{archive.name} is {plan.status}, not pending: {plan.reason}")
    existing = [target.name for target in plan.targets if os.path.lexists(target)]
    if existing:
        raise ArchiveError(
            f"{archive.name}: {', '.join(existing)} appeared beside it; not extracted"
        )
    if archive.suffix.casefold() == ".zip":
        with zipfile.ZipFile(archive) as bundle:
            for info, member in zip(bundle.infolist(), plan.members, strict=True):
                target = _target(archive, member)
                if member.directory:
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                with bundle.open(info) as source, target.open("xb") as written:
                    shutil.copyfileobj(source, written)
    else:
        tar = tar or system_tar()
        if tar is None:
            raise ArchiveError(f"{archive.name}: no bsdtar to extract a .rar archive with")
        # -k keeps any file that exists, so even a member listed twice never replaces one.
        done = run(
            [str(tar), "-x", "-k", "-f", str(archive), "-C", str(archive.parent)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        if done.returncode:
            raise ArchiveError(f"{archive.name}: tar could not extract it: {done.stderr.strip()}")
    misplaced = _misplaced(archive, plan.members)
    if misplaced:
        raise ArchiveError(
            f"{archive.name}: {len(misplaced)} members are not beside it after extraction "
            f"(first: {misplaced[0]})"
        )
