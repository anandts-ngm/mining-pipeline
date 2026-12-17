"""Files under a licence's magnetic campaign folders that the licence declares are not acquisition.

Discovery tells acquisition from re-worked copies by folder, by name and by the columns a table
holds (``acquisition.discover_campaign``). A contractor's compilation can pass all three while
holding readings that differ from the recorded ones, and then the run refuses the two records of
one reading. The licence names such a file in ``magnetic_survey.not_acquisition``, with the
SHA-256 of the bytes it examined and the basis of the declaration, and discovery reads it as
nothing, provided the file is there with those bytes. Both the area configuration and the
campaign settings check a declaration here; it imports nothing from the project so the
configuration can use it without depending on the magnetic campaign.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping

#: The fields of one declared file.
FIELDS = ("file", "sha256", "basis")
_SHA256 = re.compile(r"[0-9a-f]{64}")


def _text(entry: Mapping, name: str) -> str:
    value = entry.get(name)
    if not isinstance(value, str):
        raise ValueError(f"a not_acquisition entry needs {name} as text, not {value!r}")
    return value.strip()


def checked_entry(entry: object) -> dict[str, str]:
    """One declared file as ``{"file", "sha256", "basis"}``. ``file`` is a path relative to a
    campaign root, with ``/`` between its folders (a ``\\`` is taken as one), or a bare file name,
    which names a file of that name in any folder; ``sha256`` is held in lower case; ``basis``
    says why the file is not acquisition. ValueError for an unknown or missing field, a path that
    leaves the root, a SHA-256 that is not 64 hexadecimal digits or an empty basis."""

    if not isinstance(entry, Mapping):
        raise ValueError(
            f"a not_acquisition entry is an object with {', '.join(FIELDS)}, not {entry!r}"
        )
    unknown = sorted(str(key) for key in entry if key not in FIELDS)
    if unknown:
        raise ValueError(f"a not_acquisition entry has unknown fields: {', '.join(unknown)}")
    file = _text(entry, "file").replace("\\", "/")
    parts = file.split("/")
    if any(part in {"", ".", ".."} for part in parts) or ":" in parts[0]:
        raise ValueError(
            f"not_acquisition names {entry.get('file')!r}, which is neither a file name nor a "
            "path relative to a campaign root"
        )
    sha256 = _text(entry, "sha256").casefold()
    if not _SHA256.fullmatch(sha256):
        raise ValueError(
            f"not_acquisition gives {file} a SHA-256 that is not 64 hexadecimal digits: "
            f"{entry.get('sha256')!r}"
        )
    basis = _text(entry, "basis")
    if not basis:
        raise ValueError(f"not_acquisition names {file} without its basis")
    return {"file": file, "sha256": sha256, "basis": basis}


def checked_not_acquisition(entries: Iterable[object] | None) -> tuple[dict[str, str], ...]:
    """Declared files as ``checked_entry`` returns them, sorted by file; ValueError for an entry
    it refuses or a file declared more than once."""

    checked = sorted(
        (checked_entry(entry) for entry in entries or ()), key=lambda e: e["file"].casefold()
    )
    files = [entry["file"].casefold() for entry in checked]
    twice = sorted({file for file in files if files.count(file) > 1})
    if twice:
        raise ValueError(f"not_acquisition declares {', '.join(twice)} more than once")
    return tuple(checked)


def names_file(entry: Mapping[str, str], relative: str) -> bool:
    """Whether a checked entry names the file at ``relative``, its path relative to a campaign
    root with ``/`` between folders. Names are compared without case, as Windows compares them."""

    declared = entry["file"].casefold()
    path = relative.casefold()
    if "/" in declared:
        return path == declared
    return path.rsplit("/", 1)[-1] == declared
