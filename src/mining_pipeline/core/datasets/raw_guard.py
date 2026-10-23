"""Raw-data read-only enforcement and integrity verification.

Invariant #1: raw is read-only. Nothing in the pipeline may open a path inside the
raw archive in a write mode, and at the start of every real run we re-verify that
the raw files' SHA-256 checksums are unchanged from the archived register.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Collection, Iterable, Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

from mining_pipeline.core.datasets import paths
from mining_pipeline.core.datasets.run_artifacts import sha256_file

if TYPE_CHECKING:
    from mining_pipeline.config import InputRecord

_CHUNK = 1024 * 1024  # 1 MiB
_DUPLICATE_FOLDER = re.compile(r" \(\d+\)$")
_DIRECTORY_DATASET_SUFFIXES = frozenset({".gdb"})
_DOCUMENT_SUFFIXES = frozenset({".pdf", ".doc", ".docx", ".rtf", ".odt", ".md", ".rst"})
_TEXT_DOCUMENT_NAMES = (
    "readme",
    "read_me",
    "read-me",
    "field-note",
    "field_note",
    "field note",
    "source-note",
    "source_note",
    "explanation",
    "license",
    "licence",
    "terms",
    "metadata",
    "instructions",
)


class RawReadOnlyError(RuntimeError):
    """Raised on any attempt to open/modify a raw archive path for writing."""


class RawIntegrityError(RuntimeError):
    """Raised when a raw file's checksum no longer matches the recorded value."""


class RegisteredBoundaryError(ValueError):
    """The configured licence boundary is not a register row, or is not in the raw archive."""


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
        return sha256_file(candidate)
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


def registered_boundary_record(config, register: Iterable[InputRecord]) -> InputRecord:
    """The register row the project configuration names as its licence boundary."""

    record = next((item for item in register if item.no == config.boundary.input_no), None)
    if record is None:
        raise RegisteredBoundaryError("the configured boundary input is absent from the register")
    return record


def registered_boundary_path(
    config,
    register: Iterable[InputRecord],
    *,
    index: Mapping[str, Path] | None = None,
) -> Path:
    """The configured licence boundary under ``config.raw_root``, as the run's inputs bind it.

    ``config`` is the project configuration, whose ``boundary.input_no`` names the register row.
    ``index`` is a :func:`registered_input_index` that holds the boundary's record, given by a
    caller that resolves other inputs in the same walk of the archive.
    """

    record = registered_boundary_record(config, register)
    resolved = registered_input_index(config.raw_root, [record]) if index is None else index
    path = resolved.get(record.filename)
    if path is None:
        raise RegisteredBoundaryError(
            f"registered boundary does not resolve under {config.raw_root}: {record.filename}"
        )
    return path


def registered_ground_terrain(register):
    """The register's active elevation source for subsurface physics, ground models first.

    Sensor heights, mesh topography and electrode elevations need the ground surface, so a
    modelled terrain (GEDTM30) is preferred over surface models that include canopy and
    structures. Only rows declared ``dem-elevation`` with a declared profile qualify; a filename
    never selects terrain, which is how a retired source was once picked up by its name.
    """

    from mining_pipeline.core.methodology import load_terrain_profiles

    products = {
        profile.profile_id: profile.product_id for profile in load_terrain_profiles().dem_profiles
    }
    preference = ("GEDTM30", "COPERNICUS_GLO30", "ALOS_AW3D30")
    candidates = [
        (preference.index(products[record.processing_profile_id]), record.no, record)
        for record in register
        if record.processing_role == "dem-elevation"
        and products.get(record.processing_profile_id) in preference
        and record.filename.casefold().endswith((".tif", ".tiff"))
    ]
    return min(candidates, key=lambda item: item[:2])[2] if candidates else None


def registered_support_paths(config, register) -> tuple[Path, Path | None]:
    """The registered licence boundary and ground terrain under ``config.raw_root``, in one walk.

    The terrain is :func:`registered_ground_terrain`'s choice, or None when the register declares
    none or it does not resolve. A missing or unresolved boundary raises
    :class:`RegisteredBoundaryError`.
    """

    register = list(register)
    boundary_record = registered_boundary_record(config, register)
    terrain_record = registered_ground_terrain(register)
    selected = [boundary_record] if terrain_record is None else [boundary_record, terrain_record]
    index = registered_input_index(config.raw_root, selected)
    boundary_path = registered_boundary_path(config, register, index=index)
    return boundary_path, registered_terrain_path(config, register, index=index)


def registered_terrain_path(
    config, register, *, index: Mapping[str, Path] | None = None
) -> Path | None:
    """:func:`registered_ground_terrain`'s file under ``config.raw_root``, or None.

    ``index`` is a :func:`registered_input_index` holding the terrain's record, given by a caller
    that resolves other inputs in the same walk of the archive.
    """

    record = registered_ground_terrain(register)
    if record is None:
        return None
    resolved = registered_input_index(config.raw_root, [record]) if index is None else index
    return resolved.get(record.filename)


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


def source_bundle_files(source: Path, *, processing_role: str = "") -> tuple[Path, ...]:
    """Expand a registered dataset through its existing native transport rules."""
    from mining_pipeline.core.spatial.sidecars import bundle_members

    source = Path(source)
    if source.is_dir():
        return tuple(iter_dataset_files(source))
    companions = ()
    if processing_role == "landsat-scene":
        from mining_pipeline.core.remote_sensing.landsat import scene_files

        companions = scene_files(source)[1:]
    elif Path(str(source) + ".terrain-source.json").is_file():
        from mining_pipeline.core.terrain.global_dem import source_files

        companions = source_files(source)[1:]
    return bundle_members(source, companions=companions)


def archive_input_files(
    raw_root: Path,
    records: Collection[InputRecord],
    *,
    index: Mapping[str, Path] | None = None,
) -> tuple[Path, ...]:
    """Select registered native bundles and supplementary source documents for Phase 00.

    An archive can also contain large processed exports. Their presence does not make them
    registered observations; configured consuming methods bind those sources independently.
    The archive copy, integrity register and execution snapshot must select the same files.
    """
    raw_root = Path(raw_root)
    resolved = registered_input_index(raw_root, records) if index is None else index
    selected: set[Path] = set()
    for record in records:
        source = resolved.get(record.filename)
        if source is not None:
            selected.update(source_bundle_files(source, processing_role=record.processing_role))
    for path in iter_files(raw_root):
        suffix = path.suffix.casefold()
        if suffix in _DOCUMENT_SUFFIXES or (
            suffix == ".txt"
            and any(token in path.stem.casefold() for token in _TEXT_DOCUMENT_NAMES)
        ):
            selected.add(path)
    return tuple(sorted(selected, key=lambda path: path.relative_to(raw_root).as_posix()))


def build_checksum_records(
    raw_root: Path, *, files: Iterable[Path] | None = None
) -> list[ChecksumRecord]:
    """Compute checksums for the selected sources, or the complete tree when unspecified."""
    raw_root = Path(raw_root)
    records: list[ChecksumRecord] = []
    selected = iter_files(raw_root) if files is None else sorted(set(files))
    for p in selected:
        if not paths.accessible_path(p).is_file():
            continue
        records.append(
            ChecksumRecord(
                filename=p.name,
                relative_path=p.relative_to(raw_root).as_posix(),
                sha256=sha256_file(p),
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


def verify_against(
    raw_root: Path, expected: dict[str, str], *, files: Iterable[Path] | None = None
) -> IntegrityResult:
    """Compare current raw checksums against ``expected`` (relative_path -> sha256).

    ``new`` files (present now but not in ``expected``) are reported but do not by
    themselves fail integrity - only changed or missing recorded files do.
    """
    current = {r.relative_path: r.sha256 for r in build_checksum_records(raw_root, files=files)}
    mismatched = sorted(k for k, v in expected.items() if k in current and current[k] != v)
    missing = sorted(k for k in expected if k not in current)
    new = sorted(k for k in current if k not in expected)
    ok = not mismatched and not missing
    return IntegrityResult(ok=ok, mismatched=mismatched, missing=missing, new=new)


def verify_registered_checksums(raw_root: Path, expected: Mapping[str, str]) -> IntegrityResult:
    """Re-hash exactly the files a checksum register names and compare them with it.

    Phase 00 registers only the source bundles and documents it archives, so the comparison
    covers that closure; unrelated exports elsewhere in the archive are neither hashed nor able
    to fail the check.
    """

    root = Path(raw_root)
    files: list[Path] = []
    for relative in expected:
        candidate = root.joinpath(*PurePosixPath(relative).parts)
        if PurePosixPath(relative).is_absolute() or not _is_within(candidate, root):
            raise RawIntegrityError(f"checksum register path escapes the raw archive: {relative}")
        files.append(candidate)
    return verify_against(root, dict(expected), files=files)


def archived_source_checksums(raw_root: Path, records: Collection[InputRecord]) -> dict[str, str]:
    """``{relative_path: sha256}`` for the closure Phase 00 would archive from ``raw_root`` now."""

    root = Path(raw_root)
    return {
        record.relative_path: record.sha256
        for record in build_checksum_records(root, files=archive_input_files(root, records))
    }
