"""Verified upload of one curated results view to an external synced folder."""

from __future__ import annotations

import os
import shutil
import uuid
from dataclasses import dataclass
from pathlib import Path

from mining_pipeline.ai.fingerprint import sha256_file
from mining_pipeline.core.results_view import (
    RESULTS_SUMMARY_NAME,
    ResultsViewError,
    ResultsViewManifest,
    verify_results_view,
)
from mining_pipeline.core.run_artifacts import (
    ArtifactSealError,
    has_symlink_component,
    require_regular_file_under,
)


class ResultsUploadError(RuntimeError):
    """A curated results view could not be copied without changing its identity."""


@dataclass(frozen=True)
class ResultsUploadResult:
    destination: Path
    manifest: ResultsViewManifest
    created: bool


RESULTS_UPLOAD_DIRECTORY_NAME = "Buduunkhad"
_WINDOWS_RESERVED_NAMES = {
    "aux",
    "con",
    "nul",
    "prn",
    *(f"com{index}" for index in range(1, 10)),
    *(f"lpt{index}" for index in range(1, 10)),
}


def upload_results_view(
    results_view: Path,
    upload_root: Path,
    *,
    protected_roots: tuple[Path, ...] = (),
) -> ResultsUploadResult:
    """Install one exact curated view, using an atomic directory swap when available."""

    source = _existing_root(results_view, "curated results view")
    destination_candidate = _comparison_root(upload_root, "results upload root")
    _reject_overlap(source, destination_candidate)
    for protected in protected_roots:
        protected_root = _comparison_root(protected, "protected root")
        _reject_overlap(protected_root, destination_candidate)
    manifest = _verified_source_manifest(source)
    directory = _storage_directory(manifest)
    destination_root = _external_root(destination_candidate)
    destination = destination_root / directory
    if destination.exists():
        try:
            existing = _load_uploaded_manifest(destination)
            _verify_uploaded(destination, existing)
        except (
            ArtifactSealError,
            OSError,
            ResultsUploadError,
            ResultsViewError,
            ValueError,
        ) as exc:
            raise ResultsUploadError(str(exc)) from exc
        if existing == manifest:
            return ResultsUploadResult(
                destination=destination,
                manifest=manifest,
                created=False,
            )

    # Keep the temporary component short because Windows still applies MAX_PATH to
    # some copy operations even when the final Drive folder is within the limit.
    staging = destination_root / f".u-{uuid.uuid4().hex[:8]}"
    backup = destination_root / f".b-{uuid.uuid4().hex[:8]}"
    staging.mkdir()
    try:
        for record in manifest.files:
            source_file = require_regular_file_under(
                source,
                source / Path(record.path),
                description="curated upload source",
            )
            target = staging / Path(record.path)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source_file, target)
            if target.stat().st_size != record.size_bytes or sha256_file(target) != record.sha256:
                raise ResultsUploadError(f"uploaded file differs from source: {record.path}")
        summary_source = require_regular_file_under(
            source,
            source / RESULTS_SUMMARY_NAME,
            description="curated results summary",
        )
        shutil.copy2(summary_source, staging / RESULTS_SUMMARY_NAME)
        _verify_uploaded(staging, manifest)
        if destination.exists():
            try:
                os.replace(destination, backup)
            except PermissionError:
                _replace_locked_root(staging, destination, manifest)
                return ResultsUploadResult(
                    destination=destination,
                    manifest=manifest,
                    created=True,
                )
        try:
            os.replace(staging, destination)
            _verify_uploaded(destination, manifest)
        except Exception:
            if destination.exists():
                shutil.rmtree(destination)
            if backup.exists():
                os.replace(backup, destination)
            raise
        if backup.exists():
            shutil.rmtree(backup)
        return ResultsUploadResult(
            destination=destination,
            manifest=manifest,
            created=True,
        )
    except (ArtifactSealError, OSError, ResultsViewError, ValueError) as exc:
        raise ResultsUploadError(str(exc)) from exc
    finally:
        if staging.exists():
            shutil.rmtree(staging)


def _replace_locked_root(
    staging: Path,
    destination: Path,
    manifest: ResultsViewManifest,
) -> None:
    """Replace the contents of a destination whose root directory cannot be renamed.

    The previous upload is never deleted before its replacement is verified: existing entries
    are first *moved aside* into a sibling backup (a same-volume rename, so a locked child
    aborts before anything is lost), the staged view is copied in and verified, and only then
    is the backup discarded. Any failure restores the moved entries, so a disk-full, lock or
    verification error leaves the previously valid view in place instead of a partial one.
    """

    if destination.is_symlink() or any(path.is_symlink() for path in destination.rglob("*")):
        raise ResultsUploadError("locked results destination contains a symlink")
    backup = destination.parent / f"{destination.name}.upload-backup"
    if backup.exists():
        raise ResultsUploadError(
            f"a previous upload backup already exists and must be resolved first: {backup}"
        )
    backup.mkdir()
    moved: list[tuple[Path, Path]] = []
    try:
        for entry in tuple(destination.iterdir()):
            parked = backup / entry.name
            entry.rename(parked)
            moved.append((parked, entry))
        for entry in sorted(staging.iterdir(), key=lambda path: path.name.casefold()):
            target = destination / entry.name
            if entry.is_dir():
                shutil.copytree(entry, target)
            else:
                shutil.copy2(entry, target)
        _verify_uploaded(destination, manifest)
    except BaseException as exc:
        try:
            for entry in tuple(destination.iterdir()):
                _remove_entry(entry)
            for parked, original in moved:
                parked.rename(original)
            backup.rmdir()
        except OSError as restore_error:
            raise ResultsUploadError(
                "upload replacement failed and the previous view could not be fully "
                f"restored; the remaining originals are preserved in {backup} "
                f"(restore error: {restore_error})"
            ) from exc
        raise
    shutil.rmtree(backup)


def _remove_entry(path: Path) -> None:
    if path.is_symlink() or path.is_file():
        path.unlink()
    else:
        shutil.rmtree(path)


def _load_uploaded_manifest(root: Path) -> ResultsViewManifest:
    summary = require_regular_file_under(
        root,
        root / RESULTS_SUMMARY_NAME,
        description="uploaded results summary",
    )
    try:
        return ResultsViewManifest.model_validate_json(summary.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError) as exc:
        raise ResultsUploadError("uploaded results summary is invalid") from exc


def _verified_source_manifest(root: Path) -> ResultsViewManifest:
    try:
        return verify_results_view(root)
    except ResultsViewError as curated_error:
        try:
            manifest = _load_uploaded_manifest(root)
            _verify_uploaded(root, manifest)
        except (ArtifactSealError, OSError, ResultsUploadError, ValueError) as exc:
            raise ResultsUploadError(
                "results source is neither a valid curated view nor a verified mirror "
                f"(curated={curated_error}; mirror={exc})"
            ) from exc
        return manifest


def _is_reader_artifact(path: Path) -> bool:
    """Whether a file was written by something *reading* the results rather than producing them.

    The curated view is both the verified copy and the copy people open, and opening it writes to
    it: Google Drive drops ``desktop.ini`` into every folder, and GDAL caches raster statistics
    beside the raster as ``<name>.aux.xml`` the first time QGIS renders it. Neither is a
    deliverable, and failing the integrity check because a geologist looked at the data would
    make the check something to work around.

    Only files absent from the manifest reach this test, so a declared output can never be
    excused by it: a deliverable that goes missing or changes still fails.
    """

    name = path.name.casefold()
    return name == "desktop.ini" or name.endswith(".aux.xml")


def _verify_uploaded(root: Path, expected_manifest: ResultsViewManifest) -> None:
    manifest = _load_uploaded_manifest(root)
    if manifest != expected_manifest:
        raise ResultsUploadError("uploaded results identity differs from the curated source")
    expected = {record.path for record in manifest.files} | {RESULTS_SUMMARY_NAME}
    observed: set[str] = set()
    for path in root.rglob("*"):
        if path.is_symlink():
            raise ResultsUploadError(f"uploaded results contain a symlink: {path}")
        if not path.is_file():
            continue
        relative = path.relative_to(root).as_posix()
        if relative not in expected and _is_reader_artifact(path):
            continue
        observed.add(relative)
    if observed != expected:
        raise ResultsUploadError(
            "uploaded results file inventory changed "
            f"(added={sorted(observed - expected)}, missing={sorted(expected - observed)})"
        )
    for record in manifest.files:
        path = require_regular_file_under(
            root,
            root / Path(record.path),
            description="uploaded result",
        )
        if path.stat().st_size != record.size_bytes or sha256_file(path) != record.sha256:
            raise ResultsUploadError(f"uploaded result changed: {record.path}")


def _existing_root(path: Path, description: str) -> Path:
    candidate = Path(path).absolute()
    if has_symlink_component(candidate):
        raise ResultsUploadError(f"{description} must not use a symlink: {candidate}")
    try:
        resolved = candidate.resolve(strict=True)
    except OSError as exc:
        raise ResultsUploadError(f"{description} does not exist: {candidate}") from exc
    if not resolved.is_dir():
        raise ResultsUploadError(f"{description} is not a directory: {resolved}")
    return resolved


def _external_root(path: Path) -> Path:
    candidate = Path(path).absolute()
    if has_symlink_component(candidate):
        raise ResultsUploadError(f"results upload root must not use a symlink: {candidate}")
    try:
        candidate.mkdir(parents=True, exist_ok=True)
        resolved = candidate.resolve(strict=True)
    except OSError as exc:
        raise ResultsUploadError(f"results upload root is unavailable: {candidate}") from exc
    if not resolved.is_dir():
        raise ResultsUploadError(f"results upload root is not a directory: {resolved}")
    return resolved


def _comparison_root(path: Path, description: str) -> Path:
    candidate = Path(path).absolute()
    if has_symlink_component(candidate):
        raise ResultsUploadError(f"{description} must not use a symlink: {candidate}")
    return candidate.resolve(strict=False)


def _reject_overlap(source: Path, destination: Path) -> None:
    if source == destination or source in destination.parents or destination in source.parents:
        raise ResultsUploadError(
            f"curated results and upload roots must not overlap: {source} ; {destination}"
        )


def _storage_directory(manifest) -> Path:
    """The relative directory this view occupies beneath a storage root.

    A survey area nests inside its licence — ``nergui_undur/sant`` — so this is a path rather
    than a single component, and every component is validated separately. Views written before
    areas were nested carry no storage path and fall back to the project name, which is also why
    the mirror used to be a display name with a space in it.
    """

    declared = getattr(manifest, "storage_path", None)
    if not declared:
        return Path(_project_directory_name(manifest.project_name))
    parts = declared.split("/")
    if not parts or any(part in {"", ".", ".."} for part in parts):
        raise ResultsUploadError(f"results storage path is not a safe directory: {declared!r}")
    return Path(*[_project_directory_name(part) for part in parts])


def _project_directory_name(project_name: str) -> str:
    """Return one safe, human-readable directory component bound to the view manifest."""

    name = project_name.strip()
    if not name or name in {".", ".."} or name != project_name:
        raise ResultsUploadError("results project name is not a safe directory name")
    if len(name) > 100 or name[-1] in {" ", "."}:
        raise ResultsUploadError("results project name is not a safe directory name")
    if any(ord(character) < 32 or character in '<>:"/\\|?*' for character in name):
        raise ResultsUploadError("results project name is not a safe directory name")
    if name.partition(".")[0].casefold() in _WINDOWS_RESERVED_NAMES:
        raise ResultsUploadError("results project name is reserved by Windows")
    return name
