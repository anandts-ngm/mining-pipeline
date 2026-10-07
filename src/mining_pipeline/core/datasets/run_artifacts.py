"""Portable byte identities for publishable phase outputs recorded by a run."""

from __future__ import annotations

import hashlib
from collections.abc import Collection, Iterable
from pathlib import Path, PurePosixPath
from typing import Final

from pydantic import BaseModel, ConfigDict, Field, field_validator

from mining_pipeline.core.datasets import paths

DELIVERABLE_SUFFIXES: Final[frozenset[str]] = frozenset(
    {
        ".gpkg",
        ".qgz",
        ".xlsx",
        ".csv",
        ".docx",
        ".pdf",
        ".md",
        ".json",
        ".txt",
        ".tif",
        ".tiff",
        ".vrt",
        ".las",
        ".laz",
        ".zip",
        ".parquet",
        ".vtk",
        ".vtu",
        ".jpg",
        ".jpeg",
        ".png",
    }
)
_LEGACY_SEALED_ONLY_DELIVERABLE_SUFFIXES: Final[frozenset[str]] = frozenset(
    {".txt", ".vrt", ".zip", ".jpg", ".jpeg", ".png"}
)

#: Directories holding unmodified copies of registered raw inputs rather than deliverables.
#: The evidence-group names below are Buduunkhad's. A second area names its groups
#: differently, so its Phase 00 copies fell outside this set and were classified as
#: publishable deliverables - which then failed the seal as undeclared outputs. Callers
#: that know the area pass its configured group names through ``extra``.
WORKING_COPY_DIRS: Final[frozenset[str]] = frozenset(
    {
        "01_Tectonic_Terrane_KMZ",
        "02_DEM_ALOS_ASTERGDEM",
        "03_KOMPSAT2_MSC_L1G",
        "04_HeavyMineral_StreamSediment_Field",
        "05_Geology_Mineral_Prospectivity",
        "06_Regional_Metallogenic_L47B",
        "07_Basemap_Sentinel2_ASTER",
        "01_Input_Working_Copy",
        "00_Input_Working_Copy",
        "02_Band_Extraction",
        "03_Project_UTM47",
        "08_Supplementary_Source_Documents",
    }
)


class ArtifactSealError(RuntimeError):
    """Raised when a phase output cannot be safely sealed into a run manifest."""


def canonical_relative_path(value: str) -> str:
    """Validate a non-empty canonical POSIX path with no traversal."""

    if not value or "\\" in value:
        raise ValueError("artifact paths must be non-empty POSIX relative paths")
    path = PurePosixPath(value)
    if path.is_absolute() or any(part in {"", ".", ".."} for part in path.parts):
        raise ValueError("artifact paths must stay within their declared root")
    if path.as_posix() != value:
        raise ValueError("artifact paths must use canonical POSIX form")
    return value


class RunOutputArtifact(BaseModel):
    """One completed publishable phase output sealed by byte hash and size."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    path: str
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    size_bytes: int = Field(ge=0)

    _path_is_relative = field_validator("path")(canonical_relative_path)


def reconcile_declared_output_artifacts(
    declared_paths: Iterable[str],
    output_artifacts: Iterable[RunOutputArtifact],
    sealed_files: Iterable[RunOutputArtifact],
) -> tuple[RunOutputArtifact, ...]:
    """Validate completed artifacts and recover known classification omissions.

    Earlier manifests omitted portable VRT, text-register, ZIP and scientific image outputs
    from artifact classification. Recovery requires a declared path and its exact identity
    in the sealed-file inventory; callers still verify those sealed bytes on disk.
    """

    declared = tuple(canonical_relative_path(path) for path in declared_paths)
    outputs = tuple(output_artifacts)
    sealed = tuple(sealed_files)
    output_map = {item.path: item for item in outputs}
    sealed_map = {item.path: item for item in sealed}
    declared_set = set(declared)
    if (
        len(declared_set) != len(declared)
        or len(output_map) != len(outputs)
        or len(sealed_map) != len(sealed)
        or not set(output_map) <= declared_set
    ):
        raise ArtifactSealError("completed artifact inventory is inconsistent")

    missing = declared_set - set(output_map)
    if any(
        PurePosixPath(path).suffix.lower() not in _LEGACY_SEALED_ONLY_DELIVERABLE_SUFFIXES
        or path not in sealed_map
        for path in missing
    ):
        raise ArtifactSealError("completed artifact inventory is inconsistent")

    reconciled = output_map | {path: sealed_map[path] for path in missing}
    if any(sealed_map.get(path) != artifact for path, artifact in reconciled.items()):
        raise ArtifactSealError("completed artifact inventory is inconsistent")
    return tuple(sorted(reconciled.values(), key=lambda artifact: artifact.path))


def sha256_file(path: Path) -> str:
    """Hash a file without loading it all into memory."""

    digest = hashlib.sha256()
    with paths.accessible_path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def is_working_copy(relative: Path, *, extra: Collection[str] = ()) -> bool:
    known = WORKING_COPY_DIRS if not extra else WORKING_COPY_DIRS | {str(name) for name in extra}
    return any(part in known for part in relative.parts)


def is_publishable_relative(relative: Path, *, extra: Collection[str] = ()) -> bool:
    return (
        not is_working_copy(relative, extra=extra)
        and relative.suffix.lower() in DELIVERABLE_SUFFIXES
    )


def has_symlink_component(path: Path) -> bool:
    """Return whether any existing component from the filesystem anchor is a symlink."""

    absolute = Path(path).absolute()
    for component in (absolute, *absolute.parents):
        if component == Path(component.anchor):
            break
        if paths.accessible_path(component, resolve=False).is_symlink():
            return True
    return False


def require_regular_file_under(root: Path, path: Path, *, description: str) -> Path:
    """Return a resolved regular file only when its lexical path is link-free and contained."""

    root_path = Path(root).absolute()
    candidate = Path(path).absolute()
    if has_symlink_component(root_path) or has_symlink_component(candidate):
        raise ArtifactSealError(f"{description} must not use a symlink: {path}")
    resolved_root_access = paths.accessible_path(root_path).resolve(strict=True)
    resolved_candidate_access = paths.accessible_path(candidate).resolve(strict=True)
    try:
        relative = resolved_candidate_access.relative_to(resolved_root_access)
    except ValueError as exc:
        raise ArtifactSealError(f"{description} escapes its expected root: {path}") from exc
    if not resolved_candidate_access.is_file():
        raise ArtifactSealError(f"{description} is missing or is not a regular file: {path}")
    return root_path.resolve() / relative


def seal_output_artifacts(
    output_root: Path, outputs: Iterable[Path]
) -> tuple[RunOutputArtifact, ...]:
    """Seal each publishable output after successful phase completion."""

    root = Path(output_root).absolute()
    artifacts: list[RunOutputArtifact] = []
    seen: set[str] = set()
    for output in outputs:
        candidate = require_regular_file_under(root, Path(output), description="phase output")
        relative = candidate.relative_to(root.resolve())
        if not is_publishable_relative(relative):
            continue
        portable = relative.as_posix()
        if portable in seen:
            raise ArtifactSealError(f"phase output path is duplicated: {portable}")
        seen.add(portable)
        artifacts.append(
            RunOutputArtifact(
                path=portable,
                sha256=sha256_file(candidate),
                size_bytes=paths.accessible_path(candidate).stat().st_size,
            )
        )
    return tuple(sorted(artifacts, key=lambda artifact: artifact.path))
