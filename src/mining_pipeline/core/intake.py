"""Survey a delivery against what an area already holds, and propose what to register.

Three separate investigations this month asked the same question - did we receive everything, and
is any of it already here - and each was answered by hand against a different directory layout.
This answers it mechanically, because the question recurs: the LiDAR re-export is coming, the
Buduunkhad field campaign is still on Drive, and neither is the last delivery.

Content is the identity, not the path. A delivery arrives laid out however its producer happened
to organize it, so matching on directory structure answers the wrong question. Hashing every
candidate separates four cases that look alike in a file browser and are not alike at all: a file
already registered, a genuinely new one, the same bytes under a second name, and material the
source itself marks as not-for-analysis.

Nothing here copies or registers anything. It emits a proposal, because deciding what counts as an
input is a judgement about the data - a delivery containing a spreadsheet named "delete" and a
folder named "Historical_Source_Scans_Not_For_Analysis" is telling you something a checksum cannot.
"""

from __future__ import annotations

import csv
import hashlib
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

#: Names that mark material the producer has already excluded. Matched case-insensitively against
#: any path component, so one rule covers a file and the folder that contains it.
DEFAULT_EXCLUSION_PATTERNS: tuple[str, ...] = (
    r"^99_Excluded",
    r"^90_Reference_Only$",
    r"Not_For_Analysis",
    r"^delete$",
    r"^_?te?mp$",
    r"^~\$",  # Office lock files
    r"^\.",
)

#: Never candidates, whatever they contain.
_IGNORED_NAMES = {"desktop.ini", "thumbs.db", ".ds_store"}

#: Read size for hashing. Deliveries are large and mostly live on a network mount.
_CHUNK = 1 << 20


class Disposition(StrEnum):
    """What the survey concluded about one candidate file."""

    REGISTERED = "already-registered"
    NEW = "new"
    DUPLICATE = "duplicate-content"
    EXCLUDED = "excluded-by-rule"
    RENAMED = "registered-under-another-name"


@dataclass(frozen=True)
class Candidate:
    """One file in the delivery, and what the survey made of it."""

    path: Path
    relative: str
    size_bytes: int
    sha256: str
    disposition: Disposition
    #: The registered filename this matches, when it matches one.
    matches: str = ""
    note: str = ""

    @property
    def size_mb(self) -> float:
        return round(self.size_bytes / (1024 * 1024), 3)


@dataclass(frozen=True)
class IntakeProposal:
    """The full survey. Counts are what a reviewer reads first."""

    source_root: Path
    candidates: tuple[Candidate, ...]

    def of(self, disposition: Disposition) -> tuple[Candidate, ...]:
        return tuple(c for c in self.candidates if c.disposition is disposition)

    @property
    def counts(self) -> dict[str, int]:
        return {d.value: len(self.of(d)) for d in Disposition}

    @property
    def new_bytes(self) -> int:
        return sum(c.size_bytes for c in self.of(Disposition.NEW))


def _excluded(relative: Path, patterns: Sequence[re.Pattern[str]]) -> str:
    """Return the pattern that excludes this path, or an empty string."""

    for part in relative.parts:
        for pattern in patterns:
            if pattern.search(part):
                return pattern.pattern
    return ""


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(_CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def index_existing(*roots: Path) -> tuple[dict[str, Path], dict[str, str]]:
    """Index everything the area already holds, by basename and by content hash.

    Several roots, not one, because an area keeps its data in more than one place: the registered
    raw archive and the acquired campaign are separate trees, and a delivery contains both kinds.
    Indexing only the archive reported 116,260 camera frames and every per-block raster as new
    when all of them were already on disk under the campaign root - and the hand-written filters
    that were then needed to suppress them leaked three separate times.

    Both indexes are needed and neither is sufficient. Basename catches the ordinary case cheaply.
    Content catches the case that actually causes trouble: the same bytes delivered again under a
    different name, which a name-only check would register a second time.
    """

    by_name: dict[str, Path] = {}
    by_hash: dict[str, str] = {}
    for root in roots:
        root = Path(root)
        if not root.is_dir():
            continue
        for path in root.rglob("*"):
            if not path.is_file() or path.name.casefold() in _IGNORED_NAMES:
                continue
            by_name.setdefault(path.name.casefold(), path)
            by_hash.setdefault(sha256_file(path), path.name)
    return by_name, by_hash


def survey(
    source_root: Path,
    raw_root: Path,
    *,
    also_held: Iterable[Path] = (),
    exclusion_patterns: Iterable[str] = DEFAULT_EXCLUSION_PATTERNS,
    verify_content: bool = False,
) -> IntakeProposal:
    """Classify every file under ``source_root`` against what this area already holds.

    ``also_held`` names the other roots that count as held - the acquired campaign above all. A
    delivery is usually the producer's whole working tree, so it contains the campaign as well as
    anything new, and a survey that only knows the raw archive calls the campaign new.

    The archive is always hashed: it is local disk and cheap. The delivery is not, by default, and
    that asymmetry is the point. A delivery usually sits on a network mount, so hashing it means
    downloading every byte - paying the entire transfer cost to decide whether the transfer is
    needed. Name and size answer that well enough to plan a copy, and the files the survey calls
    new are precisely the ones that would be downloaded anyway.

    ``verify_content=True`` hashes the delivery too. Use it once the files are local, or when a
    name-and-size match has to be proven rather than assumed - it is the only mode that can tell a
    renamed copy from a genuinely new file.
    """

    patterns = [re.compile(p, re.IGNORECASE) for p in exclusion_patterns]
    source_root = Path(source_root)
    by_name, by_hash = index_existing(raw_root, *also_held)
    by_name_size = {(name, path.stat().st_size): path.name for name, path in by_name.items()}

    seen_in_delivery: dict[str, str] = {}
    candidates: list[Candidate] = []
    # Shallowest path first, then alphabetical. When a delivery carries the same bytes twice, one
    # copy is reported as new and the other as its duplicate, and which is which should not depend
    # on the alphabet: a file at the delivery root is the likelier intended copy, and one buried in
    # a subfolder the likelier stray. Ordering the walk is what makes that outcome explainable.
    for path in sorted(
        source_root.rglob("*"), key=lambda p: (len(p.relative_to(source_root).parts), p)
    ):
        if not path.is_file() or path.name.casefold() in _IGNORED_NAMES:
            continue
        relative = path.relative_to(source_root)
        rule = _excluded(relative, patterns)
        if rule:
            candidates.append(
                Candidate(
                    path=path,
                    relative=relative.as_posix(),
                    size_bytes=path.stat().st_size,
                    sha256="",
                    disposition=Disposition.EXCLUDED,
                    note=f"matched {rule}",
                )
            )
            continue

        try:
            size = path.stat().st_size
            # Reading the bytes is the expensive act, so it happens only when asked for.
            digest = sha256_file(path) if verify_content else ""
        except OSError as exc:  # noqa: PERF203 - a delivery on a network mount can fail per file
            candidates.append(
                Candidate(
                    path=path,
                    relative=relative.as_posix(),
                    size_bytes=0,
                    sha256="",
                    disposition=Disposition.NEW,
                    note=f"unreadable: {type(exc).__name__}",
                )
            )
            continue

        key = path.name.casefold()
        held = by_hash.get(digest) if verify_content else by_name_size.get((key, size))
        if held is not None:
            same_name = held.casefold() == key
            candidates.append(
                Candidate(
                    path=path,
                    relative=relative.as_posix(),
                    size_bytes=size,
                    sha256=digest,
                    disposition=(Disposition.REGISTERED if same_name else Disposition.RENAMED),
                    matches=held,
                    note=(
                        ("" if same_name else "identical bytes already held under this name")
                        if verify_content
                        else "matched on name and size; content not read"
                    ),
                )
            )
            continue

        identity = digest if verify_content else f"{key}:{size}"
        earlier = seen_in_delivery.get(identity)
        if earlier is not None:
            candidates.append(
                Candidate(
                    path=path,
                    relative=relative.as_posix(),
                    size_bytes=size,
                    sha256=digest,
                    disposition=Disposition.DUPLICATE,
                    matches=earlier,
                    note="second copy within this delivery",
                )
            )
            continue

        seen_in_delivery[identity] = relative.as_posix()
        existing = by_name.get(key)
        candidates.append(
            Candidate(
                path=path,
                relative=relative.as_posix(),
                size_bytes=size,
                sha256=digest,
                disposition=Disposition.NEW,
                matches=existing.name if existing else "",
                note=(
                    "same name already held but a different size - resolve before registering"
                    if existing
                    else ""
                ),
            )
        )
    return IntakeProposal(source_root=source_root, candidates=tuple(candidates))


PROPOSAL_COLUMNS = (
    "disposition",
    "relative_path",
    "filename",
    "size_mb",
    "sha256",
    "matches",
    "note",
    "source_path",
)


def write_proposal(proposal: IntakeProposal, destination: Path) -> Path:
    """Write the survey as CSV for review, newest question first.

    Ordered by disposition rather than by path so a reviewer reads the decisions that need making
    before the ones already settled.
    """

    order = {
        Disposition.NEW: 0,
        Disposition.RENAMED: 1,
        Disposition.DUPLICATE: 2,
        Disposition.EXCLUDED: 3,
        Disposition.REGISTERED: 4,
    }
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    rows = sorted(
        proposal.candidates, key=lambda c: (order[c.disposition], -c.size_bytes, c.relative)
    )
    with destination.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(PROPOSAL_COLUMNS)
        for c in rows:
            writer.writerow(
                [
                    c.disposition.value,
                    c.relative,
                    c.path.name,
                    f"{c.size_mb:.3f}",
                    c.sha256,
                    c.matches,
                    c.note,
                    str(c.path),
                ]
            )
    return destination
