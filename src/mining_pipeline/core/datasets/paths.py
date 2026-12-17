"""Windows-safe path helpers and the resolution of paths a specification names."""

from __future__ import annotations

import os
import re
import stat
from collections.abc import Iterator, Sequence
from pathlib import Path

#: Win32's extended-length opt-out, spelled out as its four characters so no quoting layer between
#: here and the filesystem can quietly eat one of them - which is exactly how it first shipped
#: as a three-character prefix that Windows rejected as invalid syntax.
_EXTENDED_PREFIX = "\\" + "\\" + "?" + "\\"


def windows_long_path(path: Path, *, resolve: bool = True) -> str:
    r"""A path Windows will accept past its 260-character limit.

    Win32 refuses a path over ``MAX_PATH`` unless the machine sets ``LongPathsEnabled``, which is
    off by default and is not something a pipeline can assume. The ``\\?\`` prefix opts a single
    call out of that limit. It only applies to a fully-qualified path with no ``.`` or ``..``
    segments and no forward slashes. By default the path is resolved first; ``resolve=False``
    normalizes its absolute spelling without following links, for link inspection.

    This is not hypothetical depth: mirroring one exploration area's raw sub-paths under a run
    folder once produced a 265-character target, and the copy failed with a bare "the system
    cannot find the path specified" that names no length at all.
    """

    resolved = Path(path).resolve() if resolve else Path(os.path.abspath(path))
    if os.name != "nt":
        return str(resolved)
    text = str(resolved)
    if text.startswith(_EXTENDED_PREFIX):
        return text
    if text.startswith("\\\\"):
        return _EXTENDED_PREFIX + "UNC\\" + text[2:]
    return _EXTENDED_PREFIX + text


def accessible_path(path: Path, *, resolve: bool = True) -> Path:
    """Return a filesystem-access path that remains usable past ``MAX_PATH`` on Windows."""

    return Path(windows_long_path(Path(path), resolve=resolve))


def logical_path(path: Path) -> Path:
    """Resolve a path without treating Windows' access prefix as a different source."""

    resolved = Path(path).resolve()
    text = str(resolved)
    if os.name == "nt" and text.startswith(_EXTENDED_PREFIX):
        text = text[len(_EXTENDED_PREFIX) :]
        if text.casefold().startswith("unc\\"):
            text = "\\\\" + text[4:]
        return Path(text)
    return resolved


def comparison_key(text: str) -> str | None:
    """A path's spelling for comparison: absolute, normalised, case-folded where the platform
    folds case, without Windows' extended-length prefix. None for text that is no absolute path."""

    if not text or len(text) > 4096 or "\n" in text:
        return None
    if text.startswith(_EXTENDED_PREFIX):
        text = text[len(_EXTENDED_PREFIX) :]
        if text[:4].casefold() == "unc\\":
            text = "\\\\" + text[4:]
    if not os.path.isabs(text):
        return None
    return os.path.normcase(os.path.normpath(text))


def iter_tree_paths(root: Path) -> Iterator[Path]:
    """Yield a complete deterministic tree while exposing ordinary logical paths to callers.

    ``Path.rglob`` silently omits descendants once an intermediate Windows path crosses the
    legacy 260-character boundary. Traversing from the extended-length spelling avoids that,
    while converting each result back to the caller's root keeps provenance and relative paths
    free of the platform-only ``\\?\\`` prefix.
    """

    logical_root = Path(root).resolve()
    scan_root = accessible_path(logical_root)
    scanned = sorted(scan_root.rglob("*"), key=lambda item: item.relative_to(scan_root).as_posix())
    for item in scanned:
        yield logical_root / item.relative_to(scan_root)


def iter_file_paths(root: Path) -> Iterator[Path]:
    """Yield every regular file below ``root``, including extended-length Windows paths."""

    for item in iter_tree_paths(root):
        if accessible_path(item).is_file():
            yield item


#: The bit of a Windows reparse tag that marks a name surrogate: a link to another name, as a
#: symbolic link and a junction are.
_NAME_SURROGATE = 0x20000000


def is_link(status: os.stat_result) -> bool:
    """Whether an entry, by its own status (not followed), is a link rather than what it names.

    A symbolic link is one, and so is any folder that is a Windows reparse point (a junction, a
    mount point or a placeholder), and any file whose reparse point names another file.
    ``os.path.islink`` is false for a junction, and ``os.walk`` enters one even when told not to
    follow links.
    """

    if stat.S_ISLNK(status.st_mode):
        return True
    attributes = getattr(status, "st_file_attributes", 0)
    if not attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        return False
    tag = getattr(status, "st_reparse_tag", 0)
    return bool(attributes & stat.FILE_ATTRIBUTE_DIRECTORY or tag & _NAME_SURROGATE)


def _is_folder(status: os.stat_result) -> bool:
    attributes = getattr(status, "st_file_attributes", 0)
    return stat.S_ISDIR(status.st_mode) or bool(attributes & stat.FILE_ATTRIBUTE_DIRECTORY)


def folder_entries(folder: Path, problems: list[str] | None = None) -> list[os.DirEntry[str]]:
    """What ``folder`` directly holds, by name, read through the extended-length spelling;
    nothing where it is missing or is no folder.

    Any other error is raised, or, where ``problems`` is given, said there and nothing returned.
    A caller that must see everything a folder holds, as pruning must, cannot take a folder it
    could not read for an empty one; ``Path.glob`` makes exactly that mistake silently.
    """

    try:
        with os.scandir(windows_long_path(folder, resolve=False)) as listing:
            return sorted(listing, key=lambda entry: entry.name)
    except FileNotFoundError, NotADirectoryError:
        return []
    except OSError as exc:
        if problems is None:
            raise
        problems.append(f"{folder} cannot be listed ({type(exc).__name__}: {exc})")
        return []


def tree_entries(
    root: Path, problems: list[str] | None = None
) -> Iterator[tuple[Path, os.stat_result]]:
    """Every file, folder and link below ``root`` with its own status, never entering a link.

    A link (``is_link``) is given as itself and not entered, so nothing it points at is listed.
    Each folder comes before everything in it. Folders are read through the extended-length
    spelling, and the paths are given as ``root`` spells them. A folder that cannot be listed
    raises, or, where ``problems`` is given, is said there and the walk goes on
    (``folder_entries``).
    """

    pending = [Path(os.path.abspath(root))]
    while pending:
        folder = pending.pop()
        if problems is None:
            with os.scandir(windows_long_path(folder, resolve=False)) as listing:
                entries = sorted(listing, key=lambda entry: entry.name)
        else:
            entries = folder_entries(folder, problems)
        for entry in entries:
            path = folder / entry.name
            status = entry.stat(follow_symlinks=False)
            yield path, status
            if _is_folder(status) and not is_link(status):
                pending.append(path)


def remove_tree(root: Path) -> None:
    """Delete the folder ``root`` and everything in it without following any link.

    Each link inside (``is_link``) is removed itself and what it points at is left as it was; a
    ``root`` that is itself a link is refused. A read-only file is made writable and removed,
    unless it has other names (``_remove_writable``).
    On 14 December 2026 a cleanup that walked folders with ``os.walk`` followed junctions a
    preview folder had made into a sealed run and deleted 35 of that run's files.
    """

    top = Path(os.path.abspath(root))
    status = os.lstat(windows_long_path(top, resolve=False))
    if is_link(status) or not _is_folder(status):
        raise OSError(f"{top} is a link or a file, not a folder; it is not removed")
    for path, entry in reversed(list(tree_entries(top))):
        # A folder link (a junction or a symbolic link to a folder) is removed as an empty
        # folder: Windows removes the link and leaves its target.
        remove = os.rmdir if _is_folder(entry) else os.unlink
        _remove_writable(remove, path, link=is_link(entry))
    _remove_writable(os.rmdir, top, link=False)


def _remove_writable(remove, path: Path, *, link: bool) -> None:
    """Remove ``path``; a read-only file or folder is made writable first. A link is never made
    writable, since that would change what it points at, and nor is a file with other names (a
    copy shared through a hard link, ``engine/storage/content_store.py``): only this name of it
    goes, and it stays read-only under the others."""

    access = windows_long_path(path, resolve=False)
    try:
        remove(access)
    except PermissionError:
        if link:
            raise
        if remove is os.unlink and os.lstat(access).st_nlink > 1:
            unlink_one_name(Path(access))
            return
        os.chmod(access, stat.S_IWRITE)
        remove(access)


def unlink_one_name(path: Path) -> None:
    """Remove the name ``path`` of a file, even a read-only one, leaving the file's attributes as
    they are under any other name it has.

    Windows refuses to delete a read-only name, and clearing the attribute to delete it would
    clear it for every other name of the file, since the attribute belongs to the file. Since
    Windows 10 1809 a name can be deleted with the attribute ignored (``FileDispositionInfoEx``
    with ``FILE_DISPOSITION_FLAG_IGNORE_READONLY_ATTRIBUTE``). Elsewhere removing a name never
    depends on the file's mode."""

    access = windows_long_path(path, resolve=False)
    if os.name != "nt":
        os.unlink(access)
        return
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.CreateFileW.argtypes = (
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    )
    kernel32.SetFileInformationByHandle.argtypes = (
        wintypes.HANDLE,
        ctypes.c_int,
        wintypes.LPVOID,
        wintypes.DWORD,
    )
    kernel32.SetFileInformationByHandle.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    delete, share_all, open_existing, open_reparse_point = 0x00010000, 0x7, 3, 0x00200000
    handle = kernel32.CreateFileW(
        access, delete, share_all, None, open_existing, open_reparse_point, None
    )
    if handle in (None, wintypes.HANDLE(-1).value):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        # FILE_DISPOSITION_FLAG_DELETE | POSIX_SEMANTICS | IGNORE_READONLY_ATTRIBUTE, set through
        # FileDispositionInfoEx (21).
        flags = ctypes.c_ulong(0x1 | 0x2 | 0x10)
        if not kernel32.SetFileInformationByHandle(
            handle, 21, ctypes.byref(flags), ctypes.sizeof(flags)
        ):
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        kernel32.CloseHandle(handle)


def as_roots(source) -> tuple[Path, ...]:
    """One or several source folders as a tuple of paths, in the order given."""

    if source is None:
        return ()
    if isinstance(source, str | Path):
        return (Path(source),)
    if isinstance(source, Sequence):
        return tuple(Path(item) for item in source)
    return (Path(source),)


def beside(value, base: Path) -> Path:
    """A path a specification names: an absolute one as given, a relative one beside ``base``.

    An absolute path is not resolved, so a path on a mounted or linked drive is recorded the way
    the specification wrote it.
    """

    path = Path(value).expanduser()
    return path if path.is_absolute() else (base / path).resolve()


def portable_component(value: str) -> str:
    """``value`` when it is one file or folder name that every filesystem the pipeline writes
    to accepts: not empty, no separator or reserved character, no trailing dot or space and no
    Windows device name; otherwise a ``ValueError``."""

    reserved = re.fullmatch(
        r"CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|COM[1-9¹²³]|LPT[1-9¹²³]",
        value.split(".")[0].rstrip(" ").upper(),
    )
    if (
        not value
        or value.rstrip(" .") != value
        or reserved
        or any(ord(char) < 32 or char in '<>:"/\\|?*' for char in value)
    ):
        raise ValueError("must be one safe portable path component")
    return value
