"""Delivered archives extracted beside themselves, add-only.

A contractor sends a delivery as ``.rar`` or ``.zip`` archives. Each archive's members are
listed and checked before anything is written. The archive is refused when a member path is
absolute, names a drive or an alternate data stream, climbs out with ``..`` or is a link; when a
name would be written by Windows as another name or not at all (a part ending in a dot or a space,
a reserved device name such as ``CON`` or ``COM1``, a character Windows forbids); when two members
are one file to Windows; when one of its top-level entries is also a top-level entry of another
archive waiting beside it; and when one of its top-level entries already exists beside it, unless
every member is already there with the archive's size (it was extracted before).

Extraction writes the whole archive into a fresh temporary folder, checks that the folder holds
exactly the listed members, and only then moves its top-level entries beside the archive, never
over anything there. A failure therefore leaves nothing beside the archive, and the archive itself
is always kept.

The standard library reads zip. RAR is read by bsdtar (libarchive), which Windows ships as
``C:\\Windows\\System32\\tar.exe``; Git for Windows puts a GNU tar earlier on the PATH that
cannot read RAR, so the system one is named by its full path. Windows' tar converts its arguments
and the member names it lists into the system's ANSI code page: it cannot open a path the code page
cannot hold, such as a Cyrillic delivery folder on an English system, and it skips a member whose
name the code page cannot hold. tar is therefore run inside a temporary folder holding a hard link
(or a copy) of the archive under an ASCII name and given only ASCII arguments, its listing is
decoded in that code page, and an archive with a member name the code page cannot hold is refused
before anything is extracted.
"""

from __future__ import annotations

import errno
import locale
import os
import re
import shutil
import stat
import subprocess
import tempfile
import zipfile
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path

from mining_pipeline.core.intake.add_only import os_path

ARCHIVE_SUFFIXES = (".zip", ".rar")
PENDING = "pending"
EXTRACTED = "extracted"
REFUSED = "refused"
#: Device names Windows reserves in every folder, alone or before an extension.
_RESERVED_NAMES = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        "CONIN$",
        "CONOUT$",
        *(f"{device}{digit}" for device in ("COM", "LPT") for digit in "123456789¹²³"),
    }
)
_FORBIDDEN_CHARACTERS = frozenset('<>"|?*')
#: The name tar is given for the archive, inside the temporary folder it runs in.
_TAR_ARCHIVE = "archive.rar"
#: What Windows' tar prints for each member whose name the code page cannot hold.
_UNREADABLE_NAME = "unreadable filename"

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

    @property
    def key(self) -> tuple[str, ...]:
        """The member's path as Windows compares names: in any case."""

        return tuple(part.casefold() for part in self.parts)


@dataclass(frozen=True)
class ArchivePlan:
    archive: Path
    members: tuple[Member, ...]
    status: str
    reason: str

    @property
    def targets(self) -> tuple[Path, ...]:
        """The archive's top-level entries, beside the archive.

        Names that differ only in case are one folder on Windows, so they are one target, spelt as
        the archive first names it, which is the spelling extraction creates.
        """

        tops: dict[str, str] = {}
        for member in self.members:
            if member.parts:
                tops.setdefault(member.parts[0].casefold(), member.parts[0])
        return tuple(self.archive.parent / tops[key] for key in sorted(tops))

    def holds(self, path: Path) -> bool:
        """Whether ``path`` is one of the archive's files, extracted beside it with its size.

        Only an extracted archive holds anything: a pending one is not beside it yet, and what
        lies where a refused one would go is not the archive's.
        """

        if self.status != EXTRACTED:
            return False
        path = Path(path)
        try:
            relative = path.relative_to(self.archive.parent)
        except ValueError:
            return False
        key = tuple(part.casefold() for part in relative.parts)
        return any(
            not member.directory
            and member.key == key
            and path.is_file()
            and path.stat().st_size == member.size
            for member in self.members
        )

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


def _unsafe_part(part: str) -> str | None:
    """Why Windows would not write a file of this name as it is spelled, or None."""

    if part[-1] in ". ":
        return f"has {part!r}, whose last dot or space Windows drops"
    if any(character in _FORBIDDEN_CHARACTERS or ord(character) < 32 for character in part):
        return f"has {part!r}, which holds a character Windows forbids in a name"
    if part.split(".")[0].rstrip(" ").upper() in _RESERVED_NAMES:
        return f"has {part!r}, a device name Windows reserves"
    return None


def unsafe_member(member: Member) -> str | None:
    """Why extracting ``member`` could write outside its archive's folder, or under a name other
    than its own, or None."""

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
    return next(filter(None, map(_unsafe_part, parts)), None)


@contextmanager
def _scratch() -> Iterator[Path]:
    folder = Path(tempfile.mkdtemp(prefix="intake-archive-"))
    try:
        yield folder
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def _link_for_tar(archive: Path, folder: Path) -> str:
    """Put ``archive`` in ``folder`` under an ASCII name and return that name."""

    try:
        os.link(os_path(archive), folder / _TAR_ARCHIVE)
    except OSError:
        shutil.copyfile(os_path(archive), folder / _TAR_ARCHIVE)
    return _TAR_ARCHIVE


def _tar(archive: Path, tar: Path | None) -> Path:
    tar = tar or system_tar()
    if tar is None:
        raise ArchiveError(
            f"{archive.name}: a .rar archive is read by bsdtar (Windows' "
            r"C:\Windows\System32\tar.exe), which was not found"
        )
    return tar


def _text(value: bytes | str, *, errors: str = "replace") -> str:
    """tar's output, which it writes in the locale's encoding: the ANSI code page on Windows."""

    if isinstance(value, str):
        return value
    return value.decode(locale.getencoding(), errors=errors)


def list_members(
    archive: Path, *, tar: Path | None = None, run: Runner = subprocess.run
) -> tuple[Member, ...]:
    archive = Path(archive)
    if archive.suffix.casefold() == ".zip":
        try:
            with zipfile.ZipFile(os_path(archive)) as bundle:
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
    tar = _tar(archive, tar)
    with _scratch() as folder:
        name = _link_for_tar(archive, folder)
        listed = run([str(tar), "-tvf", name], cwd=folder, capture_output=True, check=False)
    errors = _text(listed.stderr)
    if listed.returncode:
        skipped = errors.count(_UNREADABLE_NAME)
        if skipped:
            raise ArchiveError(
                f"{archive.name}: {skipped} of its member names cannot be written in this "
                f"system's code page ({locale.getencoding()}), which tar reads names in, so tar "
                "would skip those members; nothing is extracted. Extract it by hand with a tool "
                "that keeps the names, or on a system whose code page holds them"
            )
        raise ArchiveError(f"{archive.name}: tar could not list it: {errors.strip()}")
    try:
        text = _text(listed.stdout, errors="strict")
    except UnicodeDecodeError as error:
        raise ArchiveError(
            f"{archive.name}: tar listed a member name that is not text in this system's code "
            f"page ({locale.getencoding()})"
        ) from error
    return tuple(_listed_member(line) for line in text.splitlines() if line.strip())


def _listed_member(line: str) -> Member:
    """One line of ``tar -tv``: mode, links, owner, group, size, month, day, time, name."""

    fields = line.split(None, 8)
    if len(fields) != 9 or not fields[4].isdigit():
        raise ArchiveError(f"tar listed a member in an unexpected form: {line!r}")
    # tar lists a member separated by slashes whatever the archive holds, and escapes a character
    # it cannot print as a backslash sequence, which is not the name it would write.
    if "\\" in fields[8]:
        raise ArchiveError(f"tar listed a member name it had to escape: {fields[8]!r}")
    mode = fields[0]
    return Member(
        name=fields[8].rstrip("/"),
        size=int(fields[4]),
        directory=mode.startswith("d"),
        link=mode.startswith(("l", "h")),
    )


def _repeated(members: tuple[Member, ...]) -> str | None:
    """The first file member held twice, its names compared as Windows does (in any case)."""

    seen: set[tuple[str, ...]] = set()
    for member in members:
        if not member.directory and member.key in seen:
            return member.name
        seen.add(member.key)
    return None


def _misplaced(folder: Path, members: Sequence[Member]) -> list[str]:
    """Members not in ``folder`` as the archive holds them: missing, or another size."""

    misplaced = []
    for member in members:
        target = folder.joinpath(*member.parts)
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
    misplaced = _misplaced(archive.parent, members)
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


def _target_key(target: Path) -> tuple[str, str]:
    return os.path.normcase(str(target.parent)), target.name.casefold()


def _target_keys(plan: ArchivePlan) -> set[tuple[str, str]]:
    return {_target_key(target) for target in plan.targets}


def _refuse_shared_targets(plans: Sequence[ArchivePlan]) -> list[ArchivePlan]:
    """Refuse every pending archive that would extract a top-level entry another one would too.

    Extracting the first would make the second find its entry there and stop; extracting both
    into one folder would mix two deliveries' files. Neither is extracted, and both say why.
    """

    pending = [plan for plan in plans if plan.status == PENDING]
    refused = {}
    for plan in pending:
        keys = _target_keys(plan)
        others = [other for other in pending if other is not plan and keys & _target_keys(other)]
        if not others:
            continue
        theirs = set().union(*map(_target_keys, others))
        shared = sorted(target.name for target in plan.targets if _target_key(target) in theirs)
        refused[plan.archive] = replace(
            plan,
            status=REFUSED,
            reason=f"{', '.join(shared)} would also be extracted from "
            f"{', '.join(other.archive.name for other in others)} beside it, which would mix "
            "the two archives' files; neither is extracted",
        )
    return [refused.get(plan.archive, plan) for plan in plans]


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
    return _refuse_shared_targets(plans)


def extract_pending(
    folder: Path, *, tar: Path | None = None, run: Runner = subprocess.run
) -> tuple[list[ArchivePlan], list[str]]:
    """Extract every pending archive under ``folder``, then plan them all again.

    Returns the new plans and the names of the archives extracted. An archive that fails to
    extract is reported as refused with the reason, and the others are still extracted.
    """

    failed = {}
    extracted = []
    for plan in plan_archives(folder, tar=tar, run=run):
        if plan.status != PENDING:
            continue
        try:
            extract(plan, tar=tar, run=run)
        except ArchiveError as error:
            failed[plan.archive] = f"not extracted: {error}"
        else:
            extracted.append(plan.archive.name)
    plans = [
        replace(plan, status=REFUSED, reason=failed[plan.archive])
        if plan.archive in failed
        else plan
        for plan in plan_archives(folder, tar=tar, run=run)
    ]
    return plans, extracted


def _unzip(archive: Path, members: Sequence[Member], staged: Path) -> None:
    try:
        with zipfile.ZipFile(os_path(archive)) as bundle:
            for info, member in zip(bundle.infolist(), members, strict=True):
                target = staged.joinpath(*member.parts)
                if member.directory:
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                with bundle.open(info) as source, target.open("xb") as written:
                    shutil.copyfileobj(source, written)
    except (zipfile.BadZipFile, OSError, ValueError) as error:
        raise ArchiveError(f"{archive.name}: it could not be extracted: {error}") from error


def _untar(archive: Path, folder: Path, staged: Path, tar: Path, run: Runner) -> None:
    name = _link_for_tar(archive, folder)
    # -k keeps any file that exists, so even a member listed twice never replaces one.
    done = run(
        [str(tar), "-x", "-k", "-f", name, "-C", staged.name],
        cwd=folder,
        capture_output=True,
        check=False,
    )
    if done.returncode:
        raise ArchiveError(
            f"{archive.name}: tar could not extract it: {_text(done.stderr).strip()}"
        )


def _check_staged(archive: Path, members: Sequence[Member], staged: Path) -> None:
    """The staging folder must hold exactly the listed members, each with its size."""

    misplaced = _misplaced(staged, members)
    if misplaced:
        raise ArchiveError(
            f"{archive.name}: {len(misplaced)} of its members were not extracted as listed "
            f"(first: {misplaced[0]})"
        )
    expected = {member.key[:depth] for member in members for depth in range(1, len(member.key) + 1)}
    for path in staged.rglob("*"):
        relative = path.relative_to(staged)
        if tuple(part.casefold() for part in relative.parts) not in expected:
            raise ArchiveError(
                f"{archive.name}: extracting it wrote {relative.as_posix()}, which its listing "
                "does not hold"
            )


def _remove(path: Path) -> None:
    if os.path.isdir(os_path(path)):
        shutil.rmtree(os_path(path))
    elif os.path.lexists(os_path(path)):
        os.unlink(os_path(path))


def _move(source: Path, target: Path) -> None:
    """Move ``source`` to ``target``, which must not exist, so that it arrives whole.

    Within one volume a rename does it in one step, and Windows refuses to rename onto anything
    that exists. Across volumes the entry is copied beside its target under a name of its own and
    then renamed into place, so a failed copy never leaves a part of it under the target's name.
    """

    try:
        os.rename(os_path(source), os_path(target))
        return
    except OSError as error:
        if error.errno != errno.EXDEV:
            raise
    landing = target.with_name(f".{target.name}.intake-{os.getpid()}")
    try:
        if source.is_dir():
            shutil.copytree(os_path(source), os_path(landing))
        else:
            shutil.copyfile(os_path(source), os_path(landing))
        os.rename(os_path(landing), os_path(target))
    finally:
        _remove(landing)


def _move_into_place(plan: ArchivePlan, staged: Path) -> None:
    """Move the staged top-level entries beside the archive, all of them or none."""

    archive = plan.archive
    present = [target.name for target in plan.targets if os.path.lexists(target)]
    if present:
        raise ArchiveError(
            f"{archive.name}: {', '.join(present)} appeared beside it; not extracted"
        )
    moved: list[Path] = []
    try:
        for target in plan.targets:
            _move(staged / target.name, target)
            moved.append(target)
    except OSError as error:
        # The entries already moved were created by this call a moment ago; taking them back
        # removes nothing the folder held before, and leaves no half-extracted archive there.
        for target in reversed(moved):
            try:
                os.rename(os_path(target), os_path(staged / target.name))
            except OSError:
                _remove(target)
        raise ArchiveError(
            f"{archive.name}: its files could not be moved beside it ({error}); none were"
        ) from error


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
    with _scratch() as folder:
        staged = folder / "staged"
        staged.mkdir()
        if archive.suffix.casefold() == ".zip":
            _unzip(archive, plan.members, staged)
        else:
            _untar(archive, folder, staged, _tar(archive, tar), run)
        _check_staged(archive, plan.members, staged)
        _move_into_place(plan, staged)
    misplaced = _misplaced(archive.parent, plan.members)
    if misplaced:
        raise ArchiveError(
            f"{archive.name}: {len(misplaced)} members are not beside it after extraction "
            f"(first: {misplaced[0]})"
        )
