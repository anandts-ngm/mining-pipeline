"""Read-only storage accounting and fail-closed cleanup of run-local data."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
from collections.abc import Collection, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal, cast

from mining_pipeline.core import winpath
from mining_pipeline.core.evidence_manifest import (
    EVIDENCE_CATALOG_FILENAME,
    EVIDENCE_MANIFEST_FILENAME,
    EvidenceCatalogEntry,
    EvidenceManifest,
    EvidenceSourceKind,
)
from mining_pipeline.core.results_view import ResultsViewManifest
from mining_pipeline.core.run_artifacts import (
    RunOutputArtifact,
    has_symlink_component,
    sha256_file,
)
from mining_pipeline.core.run_storage import (
    CURRENT_VIEW_FILENAME,
    RUN_LAYOUT_VERSION,
    SUPPORTED_CURRENT_VIEW_FORMAT_VERSIONS,
    SUPPORTED_RUN_MANIFEST_FORMAT_VERSIONS,
    ProjectExecutionLock,
    RunStorageError,
    SourcePhaseBinding,
    validate_run_id,
)

__all__ = [
    "ProtectedArtifact",
    "RunStorageEntry",
    "StorageAudit",
    "StorageGcPlan",
    "StorageGcResult",
    "StorageGcTarget",
    "StorageMaintenanceError",
    "StorageMaintenanceRoots",
    "StorageReference",
    "TreeUsage",
    "apply_storage_gc",
    "audit_storage",
    "plan_storage_gc",
]

RESULTS_SUMMARY_NAME = "run-summary.json"
RUNS_ROOT_METADATA_NAMES = frozenset(
    {
        ".pipeline.lock",
        ".input-hash-cache.sqlite3",
        ".input-hash-cache.sqlite3-shm",
        ".input-hash-cache.sqlite3-wal",
    }
)

ReferenceKind = Literal[
    "ai-run-manifest",
    "current-view",
    "evidence-authority",
    "results-view",
    "run-manifest",
    "execution-lock",
]
RunState = Literal["complete", "failed", "incomplete", "invalid"]
RunKind = Literal["pipeline", "phase03-ai", "phase03-ai-batch", "unknown"]
TargetKind = Literal["run", "staging"]

_AI_SESSION_MANIFEST = Path("ai/phases/03/ai-first-manifest.json")
_AI_BATCH_MANIFEST = Path("ai/phases/03/ai-first-batch-manifest.json")


class StorageMaintenanceError(RuntimeError):
    """Storage cannot be inspected or changed without risking referenced data."""


@dataclass(frozen=True)
class StorageMaintenanceRoots:
    """The pipeline-owned roots understood by storage maintenance."""

    runs_root: Path
    current_root: Path
    results_root: Path
    evidence_root: Path


@dataclass(frozen=True)
class TreeUsage:
    """A metadata-only snapshot of one directory tree."""

    exists: bool
    size_bytes: int
    file_count: int
    directory_count: int
    unsafe_entry_count: int
    error_count: int
    snapshot_sha256: str

    @property
    def empty(self) -> bool:
        return self.file_count == 0 and self.directory_count == 0

    @property
    def safe(self) -> bool:
        return self.exists and self.unsafe_entry_count == 0 and self.error_count == 0


@dataclass(frozen=True)
class StorageReference:
    """One durable reason a run must be retained."""

    source_kind: ReferenceKind
    source_path: Path
    run_id: str
    artifact_path: str | None = None


@dataclass(frozen=True)
class ProtectedArtifact:
    """An exact run-relative artifact, or phase directory, referenced outside its run."""

    run_id: str
    path: str
    source_kind: ReferenceKind
    source_path: Path


@dataclass(frozen=True)
class RunStorageEntry:
    """Storage and lifecycle state for one portable direct child of the runs root."""

    run_id: str
    run_kind: RunKind
    path: Path
    state: RunState
    manifest_path: Path
    usage: TreeUsage
    staging_usage: TreeUsage
    manifest_valid: bool

    @property
    def has_incomplete_staging(self) -> bool:
        return self.staging_usage.exists and not self.staging_usage.empty


@dataclass(frozen=True)
class StorageAudit:
    """A complete, non-mutating inventory and reference analysis."""

    roots: StorageMaintenanceRoots
    scanned_at: datetime
    runs_usage: TreeUsage
    current_usage: TreeUsage
    results_usage: TreeUsage
    evidence_usage: TreeUsage
    runs: tuple[RunStorageEntry, ...]
    references: tuple[StorageReference, ...]
    protected_artifacts: tuple[ProtectedArtifact, ...]
    unmanaged_entries: tuple[Path, ...]
    warnings: tuple[str, ...]
    protection_complete: bool
    audit_id: str

    @property
    def protected_run_ids(self) -> tuple[str, ...]:
        return tuple(sorted({reference.run_id for reference in self.references}))

    @property
    def active_run_ids(self) -> tuple[str, ...]:
        return tuple(
            sorted(
                {
                    reference.run_id
                    for reference in self.references
                    if reference.source_kind == "execution-lock"
                }
            )
        )

    @property
    def orphan_runs(self) -> tuple[RunStorageEntry, ...]:
        protected = set(self.protected_run_ids)
        return tuple(entry for entry in self.runs if entry.run_id not in protected)

    @property
    def incomplete_staging(self) -> tuple[RunStorageEntry, ...]:
        return tuple(entry for entry in self.runs if entry.has_incomplete_staging)


@dataclass(frozen=True)
class StorageGcTarget:
    """One exact directory approved for consideration by a storage plan."""

    target_id: str
    kind: TargetKind
    run_id: str
    relative_path: str
    reason: str
    size_bytes: int
    file_count: int
    directory_count: int
    snapshot_sha256: str


@dataclass(frozen=True)
class StorageGcPlan:
    """An immutable deletion proposal; creating it never changes storage."""

    roots: StorageMaintenanceRoots
    audit_id: str
    created_at: datetime
    targets: tuple[StorageGcTarget, ...]
    plan_id: str


@dataclass(frozen=True)
class StorageGcResult:
    """The selected proposal and, only when requested, the directories removed."""

    plan_id: str
    apply_requested: bool
    selected_target_ids: tuple[str, ...]
    deleted_target_ids: tuple[str, ...]
    planned_reclaim_bytes: int
    reclaimed_bytes: int


@dataclass(frozen=True)
class _TreeSnapshot:
    usage: TreeUsage
    issues: tuple[str, ...]


@dataclass(frozen=True)
class _ManifestData:
    run_id: str
    state: RunState
    manifest_sha256: str
    source_phases: tuple[SourcePhaseBinding, ...]
    phase_sha256: tuple[tuple[str, str], ...]
    phase_inventory_sha256: tuple[tuple[str, str], ...]
    phase_artifacts: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class _AiBatchSessionBinding:
    run_id: str
    session_id: str
    manifest_path: str
    manifest_sha256: str
    review_package_path: str
    integrated_project_path: str


@dataclass(frozen=True)
class _AiManifestData:
    run_id: str
    run_kind: Literal["phase03-ai", "phase03-ai-batch"]
    manifest_path: Path
    manifest_sha256: str
    pipeline_run_id: str
    session_id: str | None = None
    review_package_path: str | None = None
    integrated_project_path: str | None = None
    sessions: tuple[_AiBatchSessionBinding, ...] = ()


def audit_storage(
    runs_root: Path,
    current_root: Path,
    results_root: Path,
    evidence_root: Path | None = None,
) -> StorageAudit:
    """Inspect pipeline storage without hashing file contents or changing any path."""

    roots = _validated_roots(
        runs_root,
        current_root,
        results_root,
        evidence_root or Path(runs_root).parent / "evidence-authority",
    )
    run_snapshot = _snapshot_tree(roots.runs_root)
    current_snapshot = _snapshot_tree(roots.current_root)
    results_snapshot = _snapshot_tree(roots.results_root)
    evidence_snapshot = _snapshot_tree(roots.evidence_root)
    warnings = [
        *run_snapshot.issues,
        *current_snapshot.issues,
        *results_snapshot.issues,
        *evidence_snapshot.issues,
    ]
    protection_complete = not warnings

    entries: list[RunStorageEntry] = []
    manifests: dict[str, _ManifestData] = {}
    ai_manifests: dict[str, _AiManifestData] = {}
    unmanaged: list[Path] = []
    if roots.runs_root.exists():
        try:
            children = sorted(roots.runs_root.iterdir(), key=lambda path: path.name.casefold())
        except OSError as exc:
            children = []
            warnings.append(f"cannot list runs root {roots.runs_root}: {exc}")
            protection_complete = False
        for child in children:
            if child.name in RUNS_ROOT_METADATA_NAMES:
                continue
            if _is_link_like(child) or not child.is_dir():
                unmanaged.append(child)
                continue
            try:
                run_id = validate_run_id(child.name)
            except (RuntimeError, ValueError):
                unmanaged.append(child)
                continue
            manifest, ai_manifest, run_kind, manifest_path, manifest_issue = (
                _read_owned_run_manifest(child, run_id)
            )
            if manifest_issue is not None:
                warnings.append(manifest_issue)
                # An unowned or malformed run cannot establish durable references. Keep the
                # diagnostic, then let current/results/evidence bindings protect it or fail closed.
            if manifest is not None:
                manifests[run_id] = manifest
            if ai_manifest is not None:
                ai_manifests[run_id] = ai_manifest
            usage_snapshot = _snapshot_tree(child)
            staging_snapshot = _snapshot_tree(child / "staging")
            warnings.extend(usage_snapshot.issues)
            warnings.extend(staging_snapshot.issues)
            if usage_snapshot.issues or staging_snapshot.issues:
                protection_complete = False
            entries.append(
                RunStorageEntry(
                    run_id=run_id,
                    run_kind=run_kind,
                    path=child.absolute(),
                    state=(
                        manifest.state
                        if manifest is not None
                        else "complete"
                        if ai_manifest is not None
                        else "invalid"
                    ),
                    manifest_path=manifest_path.absolute(),
                    usage=usage_snapshot.usage,
                    staging_usage=staging_snapshot.usage,
                    manifest_valid=manifest is not None or ai_manifest is not None,
                )
            )

    references: list[StorageReference] = []
    artifacts: list[ProtectedArtifact] = []
    manifest_index = {
        (run_id, phase_id): tuple(
            path
            for candidate_phase, path in manifest.phase_artifacts
            if candidate_phase == phase_id
        )
        for run_id, manifest in manifests.items()
        for phase_id, _path in manifest.phase_artifacts
    }

    ai_references, ai_artifacts, ai_issues = _ai_run_references(
        roots.runs_root,
        manifests,
        ai_manifests,
        manifest_index,
    )
    references.extend(ai_references)
    artifacts.extend(ai_artifacts)
    warnings.extend(ai_issues)
    if ai_issues:
        protection_complete = False

    for owner_run_id, manifest in manifests.items():
        for binding in manifest.source_phases:
            source_run_id = binding.source_run_id
            phase_id = binding.phase_id
            source = roots.runs_root / owner_run_id / "run_manifest.json"
            references.append(
                StorageReference(
                    source_kind="run-manifest",
                    source_path=source,
                    run_id=source_run_id,
                    artifact_path=f"phases/{phase_id}",
                )
            )
            artifacts.append(
                ProtectedArtifact(
                    run_id=source_run_id,
                    path=f"phases/{phase_id}",
                    source_kind="run-manifest",
                    source_path=source,
                )
            )
            source_manifest = manifests.get(source_run_id)
            source_phase_hashes = (
                dict(source_manifest.phase_sha256) if source_manifest is not None else {}
            )
            if source_manifest is None:
                warnings.append(f"run {owner_run_id} references missing source run {source_run_id}")
                protection_complete = False
            elif (
                binding.source_manifest_sha256 != source_manifest.manifest_sha256
                or source_phase_hashes.get(phase_id) != binding.source_phase_sha256
            ):
                warnings.append(
                    f"run {owner_run_id} source binding for Phase {phase_id} does not match "
                    f"run {source_run_id}"
                )
                protection_complete = False

    current_references, current_issues = _current_view_references(
        roots.current_root,
        manifests,
    )
    references.extend(current_references)
    warnings.extend(current_issues)
    if current_issues:
        protection_complete = False
    for reference in current_references:
        if reference.artifact_path is None:
            continue
        phase_id = reference.artifact_path.removeprefix("phases/")
        exact = manifest_index.get((reference.run_id, phase_id), ())
        if exact:
            artifacts.extend(
                ProtectedArtifact(
                    run_id=reference.run_id,
                    path=path,
                    source_kind="current-view",
                    source_path=reference.source_path,
                )
                for path in exact
            )
        else:
            artifacts.append(
                ProtectedArtifact(
                    run_id=reference.run_id,
                    path=reference.artifact_path,
                    source_kind="current-view",
                    source_path=reference.source_path,
                )
            )

    results_references, results_artifacts, result_issues = _results_references(
        roots.results_root,
        manifests,
        frozenset(manifests) | frozenset(ai_manifests),
        roots.runs_root,
    )
    references.extend(results_references)
    artifacts.extend(results_artifacts)
    warnings.extend(result_issues)
    if result_issues:
        protection_complete = False

    evidence_references, evidence_artifacts, evidence_issues = _evidence_references(
        roots.evidence_root
    )
    references.extend(evidence_references)
    artifacts.extend(evidence_artifacts)
    warnings.extend(evidence_issues)
    if evidence_issues:
        protection_complete = False

    lock_references, lock_issues = _execution_lock_references(roots.runs_root)
    references.extend(lock_references)
    warnings.extend(lock_issues)
    if lock_issues:
        protection_complete = False

    references_tuple = tuple(
        sorted(
            set(references),
            key=lambda item: (
                item.run_id,
                item.source_kind,
                item.source_path.as_posix(),
                item.artifact_path or "",
            ),
        )
    )
    artifacts_tuple = tuple(
        sorted(
            set(artifacts),
            key=lambda item: (
                item.run_id,
                item.path,
                item.source_kind,
                item.source_path.as_posix(),
            ),
        )
    )
    audit_id = _json_sha256(
        {
            "roots": [
                str(roots.runs_root),
                str(roots.current_root),
                str(roots.results_root),
                str(roots.evidence_root),
            ],
            "root_snapshots": [
                run_snapshot.usage.snapshot_sha256,
                current_snapshot.usage.snapshot_sha256,
                results_snapshot.usage.snapshot_sha256,
                evidence_snapshot.usage.snapshot_sha256,
            ],
            "runs": [
                [entry.run_id, entry.run_kind, entry.state, entry.usage.snapshot_sha256]
                for entry in sorted(entries, key=lambda item: item.run_id)
            ],
            "references": [
                [
                    reference.source_kind,
                    str(reference.source_path),
                    reference.run_id,
                    reference.artifact_path,
                ]
                for reference in references_tuple
            ],
            "protection_complete": protection_complete,
        }
    )
    return StorageAudit(
        roots=roots,
        scanned_at=datetime.now(UTC),
        runs_usage=run_snapshot.usage,
        current_usage=current_snapshot.usage,
        results_usage=results_snapshot.usage,
        evidence_usage=evidence_snapshot.usage,
        runs=tuple(sorted(entries, key=lambda item: item.run_id)),
        references=references_tuple,
        protected_artifacts=artifacts_tuple,
        unmanaged_entries=tuple(sorted(unmanaged)),
        warnings=tuple(sorted(set(warnings))),
        protection_complete=protection_complete,
        audit_id=audit_id,
    )


def plan_storage_gc(
    audit: StorageAudit,
    *,
    include_orphan_runs: bool = True,
    include_recoverable_staging: bool = False,
) -> StorageGcPlan:
    """Create a report-only plan from an audit whose durable references were fully readable."""

    if not audit.protection_complete:
        raise StorageMaintenanceError(
            "storage references are incomplete; resolve audit warnings before planning deletion"
        )
    protected = set(audit.protected_run_ids)
    active = set(audit.active_run_ids)
    targets: list[StorageGcTarget] = []
    for entry in audit.runs:
        if entry.run_id in active:
            continue
        orphan = entry.run_id not in protected
        if orphan and include_orphan_runs and entry.usage.safe:
            targets.append(_gc_target(entry, "run", "run is not referenced by a retained view"))
            continue
        if not entry.has_incomplete_staging or not entry.staging_usage.safe:
            continue
        recoverable = entry.state in {"failed", "incomplete", "invalid"}
        if recoverable and not include_recoverable_staging:
            continue
        reason = (
            "recoverable partial staging was explicitly included"
            if recoverable
            else "completed run retains unsealed staging"
        )
        targets.append(_gc_target(entry, "staging", reason))
    target_tuple = tuple(sorted(targets, key=lambda item: item.target_id))
    created_at = datetime.now(UTC)
    plan_id = _plan_identity(audit.roots, audit.audit_id, target_tuple)
    return StorageGcPlan(
        roots=audit.roots,
        audit_id=audit.audit_id,
        created_at=created_at,
        targets=target_tuple,
        plan_id=plan_id,
    )


def apply_storage_gc(
    plan: StorageGcPlan,
    *,
    target_ids: Collection[str],
    apply: bool = False,
) -> StorageGcResult:
    """Validate selected plan targets and delete them only when ``apply`` is true."""

    expected_plan_id = _plan_identity(plan.roots, plan.audit_id, plan.targets)
    if plan.plan_id != expected_plan_id:
        raise StorageMaintenanceError("storage cleanup plan identity is invalid")
    requested = tuple(sorted(target_ids))
    if not requested or len(requested) != len(set(requested)):
        raise StorageMaintenanceError("select one or more unique cleanup target IDs")
    target_map = {target.target_id: target for target in plan.targets}
    if len(target_map) != len(plan.targets) or not set(requested) <= set(target_map):
        raise StorageMaintenanceError("cleanup selection is not an exact subset of the plan")
    selected = tuple(target_map[target_id] for target_id in requested)
    _reject_nested_targets(selected)
    planned_bytes = sum(target.size_bytes for target in selected)
    if not apply:
        return StorageGcResult(
            plan_id=plan.plan_id,
            apply_requested=False,
            selected_target_ids=requested,
            deleted_target_ids=(),
            planned_reclaim_bytes=planned_bytes,
            reclaimed_bytes=0,
        )

    fresh = audit_storage(
        plan.roots.runs_root,
        plan.roots.current_root,
        plan.roots.results_root,
        plan.roots.evidence_root,
    )
    if not fresh.protection_complete:
        raise StorageMaintenanceError(
            "storage references changed or became unreadable; no cleanup was applied"
        )
    if fresh.active_run_ids:
        raise StorageMaintenanceError("pipeline execution lock is active; no cleanup was applied")
    cleanup_lock_id = f"storage-gc-{plan.plan_id[:16]}"
    deleted: list[str] = []
    reclaimed = 0
    try:
        with ProjectExecutionLock(plan.roots.runs_root, cleanup_lock_id):
            locked_audit = audit_storage(
                plan.roots.runs_root,
                plan.roots.current_root,
                plan.roots.results_root,
                plan.roots.evidence_root,
            )
            if not locked_audit.protection_complete or set(locked_audit.active_run_ids) != {
                cleanup_lock_id
            }:
                raise StorageMaintenanceError(
                    "storage references changed while acquiring the cleanup lock"
                )
            locked_runs = {entry.run_id: entry for entry in locked_audit.runs}
            for target in selected:
                _validate_fresh_target(target, locked_audit, locked_runs)
            for target in selected:
                path = _exact_target_path(plan.roots, target)
                snapshot = _snapshot_tree(path)
                if snapshot.issues or snapshot.usage.snapshot_sha256 != target.snapshot_sha256:
                    raise StorageMaintenanceError(
                        f"cleanup target changed after planning: {target.target_id}"
                    )
                try:
                    shutil.rmtree(winpath.extended_length_path(path))
                except OSError as exc:
                    raise StorageMaintenanceError(
                        f"cleanup target could not be removed: {target.target_id}: {exc}"
                    ) from exc
                if path.exists():
                    raise StorageMaintenanceError(
                        f"cleanup target still exists: {target.target_id}"
                    )
                deleted.append(target.target_id)
                reclaimed += target.size_bytes
    except RunStorageError as exc:
        raise StorageMaintenanceError(str(exc)) from exc
    return StorageGcResult(
        plan_id=plan.plan_id,
        apply_requested=True,
        selected_target_ids=requested,
        deleted_target_ids=tuple(deleted),
        planned_reclaim_bytes=planned_bytes,
        reclaimed_bytes=reclaimed,
    )


def _validated_roots(
    runs_root: Path,
    current_root: Path,
    results_root: Path,
    evidence_root: Path,
) -> StorageMaintenanceRoots:
    values = tuple(
        Path(value).absolute() for value in (runs_root, current_root, results_root, evidence_root)
    )
    for value in values:
        if has_symlink_component(value) or _is_link_like(value):
            raise StorageMaintenanceError(f"storage root must not use a link or junction: {value}")
        if value.exists() and not value.is_dir():
            raise StorageMaintenanceError(f"storage root is not a directory: {value}")
    resolved = tuple(value.resolve(strict=False) for value in values)
    for index, left in enumerate(resolved):
        for right in resolved[index + 1 :]:
            if left == right or left in right.parents or right in left.parents:
                raise StorageMaintenanceError(
                    f"storage maintenance roots overlap: {left} ; {right}"
                )
    return StorageMaintenanceRoots(*resolved)


def _read_owned_run_manifest(
    run: Path,
    run_id: str,
) -> tuple[
    _ManifestData | None,
    _AiManifestData | None,
    RunKind,
    Path,
    str | None,
]:
    markers: tuple[tuple[RunKind, Path], ...] = (
        ("pipeline", run / "run_manifest.json"),
        ("phase03-ai", run / _AI_SESSION_MANIFEST),
        ("phase03-ai-batch", run / _AI_BATCH_MANIFEST),
    )
    present = tuple((kind, path) for kind, path in markers if os.path.lexists(path))
    if len(present) != 1:
        names = [path.relative_to(run).as_posix() for _kind, path in present]
        issue = (
            f"run {run_id} has no recognized owned manifest"
            if not present
            else f"run {run_id} has ambiguous owned manifests: {names}"
        )
        fallback = present[0][1] if present else markers[0][1]
        return None, None, "unknown", fallback, issue

    run_kind, manifest_path = present[0]
    if run_kind == "pipeline":
        manifest, issue = _read_run_manifest(manifest_path, run_id)
        return manifest, None, run_kind, manifest_path, issue
    if run_kind == "phase03-ai":
        manifest, issue = _read_ai_session_manifest(manifest_path, run_id)
    else:
        manifest, issue = _read_ai_batch_manifest(manifest_path, run_id)
    return None, manifest, run_kind, manifest_path, issue


def _read_ai_session_manifest(
    path: Path,
    run_id: str,
) -> tuple[_AiManifestData | None, str | None]:
    if not path.is_file() or _is_link_like(path) or has_symlink_component(path):
        return None, f"AI run {run_id} has no safe readable {_AI_SESSION_MANIFEST.as_posix()}"
    try:
        from mining_pipeline.geospatial_ai.ai_first import Phase03AIFirstManifest
        from mining_pipeline.geospatial_ai.phase03_handoff import (
            REVIEW_GPKG_NAME,
            REVIEW_MANIFEST_NAME,
            REVIEW_QGZ_NAME,
            ReviewPackageManifest,
        )

        manifest = Phase03AIFirstManifest.model_validate(_read_json_object(path))
        if manifest.ai_run_id != run_id or path.parents[3].name != run_id:
            raise ValueError("AI manifest identity does not match its run directory")
        run = path.parents[3]
        expected: dict[str, str] = {
            manifest.draft_gpkg_path: manifest.draft_gpkg_sha256,
            manifest.draft_qgz_path: manifest.draft_qgz_sha256,
            manifest.integrated_project_path: manifest.integrated_project_sha256,
        }
        for task in manifest.tasks:
            previous = expected.setdefault(task.response_path, task.response_sha256)
            if previous != task.response_sha256:
                raise ValueError("AI manifest assigns conflicting hashes to one response path")
            previous = expected.setdefault(
                task.validated_response_path,
                task.validated_response_sha256,
            )
            if previous != task.validated_response_sha256:
                raise ValueError("AI manifest assigns conflicting hashes to one validated path")
            _require_safe_run_directory(run, task.request_package_path, "AI request package")
        for relative, digest in expected.items():
            _require_bound_run_file(run, relative, digest=digest)

        review_root = _require_safe_run_directory(
            run,
            manifest.review_package_path,
            "AI review package",
        )
        review_manifest_path = _require_bound_run_file(
            review_root,
            REVIEW_MANIFEST_NAME,
        )
        review_manifest = ReviewPackageManifest.model_validate(
            _read_json_object(review_manifest_path)
        )
        if (
            review_manifest.run_id != run_id
            or review_manifest.package_id != manifest.review_package_id
        ):
            raise ValueError("AI review package identity contradicts the AI run manifest")
        _require_bound_run_file(review_root, REVIEW_GPKG_NAME)
        _require_bound_run_file(
            review_root,
            REVIEW_QGZ_NAME,
            digest=review_manifest.qgis_project_sha256,
        )
        for relative, digest in review_manifest.source_preview_files:
            _require_bound_run_file(review_root, relative, digest=digest)
        if review_manifest.existing_evidence_relative_path is not None:
            assert review_manifest.existing_evidence_sha256 is not None
            _require_bound_run_file(
                review_root,
                review_manifest.existing_evidence_relative_path,
                digest=review_manifest.existing_evidence_sha256,
            )
    except (OSError, RuntimeError, UnicodeError, ValueError) as exc:
        return None, f"AI run {run_id} manifest is invalid: {exc}"
    return (
        _AiManifestData(
            run_id=run_id,
            run_kind="phase03-ai",
            manifest_path=path.absolute(),
            manifest_sha256=sha256_file(path),
            pipeline_run_id=manifest.pipeline_run_id,
            session_id=manifest.session_id,
            review_package_path=manifest.review_package_path,
            integrated_project_path=manifest.integrated_project_path,
        ),
        None,
    )


def _read_ai_batch_manifest(
    path: Path,
    run_id: str,
) -> tuple[_AiManifestData | None, str | None]:
    if not path.is_file() or _is_link_like(path) or has_symlink_component(path):
        return None, f"AI batch {run_id} has no safe readable {_AI_BATCH_MANIFEST.as_posix()}"
    try:
        from mining_pipeline.geospatial_ai.ai_first import Phase03AIBatchManifest

        manifest = Phase03AIBatchManifest.model_validate(_read_json_object(path))
        if manifest.batch_run_id != run_id or path.parents[3].name != run_id:
            raise ValueError("AI batch identity does not match its run directory")
        sessions = tuple(
            _AiBatchSessionBinding(
                run_id=item.ai_run_id,
                session_id=item.session_id,
                manifest_path=item.manifest_path,
                manifest_sha256=item.manifest_sha256,
                review_package_path=item.review_package_path,
                integrated_project_path=item.integrated_project_path,
            )
            for item in manifest.sessions
        )
    except (OSError, RuntimeError, UnicodeError, ValueError) as exc:
        return None, f"AI batch {run_id} manifest is invalid: {exc}"
    return (
        _AiManifestData(
            run_id=run_id,
            run_kind="phase03-ai-batch",
            manifest_path=path.absolute(),
            manifest_sha256=sha256_file(path),
            pipeline_run_id=manifest.pipeline_run_id,
            sessions=sessions,
        ),
        None,
    )


def _require_safe_run_directory(root: Path, relative: str, description: str) -> Path:
    if not _safe_run_relative(relative, run_id=None):
        raise ValueError(f"{description} path is unsafe")
    candidate = root / Path(relative)
    if not candidate.is_dir() or _is_link_like(candidate) or has_symlink_component(candidate):
        raise ValueError(f"{description} is missing or unsafe")
    try:
        candidate.resolve(strict=True).relative_to(root.resolve(strict=True))
    except (OSError, ValueError) as exc:
        raise ValueError(f"{description} escapes its run directory") from exc
    return candidate


def _require_bound_run_file(
    root: Path,
    relative: str,
    *,
    digest: str | None = None,
    size_bytes: int | None = None,
) -> Path:
    if not _safe_run_relative(relative, run_id=None):
        raise ValueError("run artifact path is unsafe")
    candidate = root / Path(relative)
    if not candidate.is_file() or _is_link_like(candidate) or has_symlink_component(candidate):
        raise ValueError(f"run artifact is missing or unsafe: {relative}")
    try:
        candidate.resolve(strict=True).relative_to(root.resolve(strict=True))
    except (OSError, ValueError) as exc:
        raise ValueError(f"run artifact escapes its owner: {relative}") from exc
    if size_bytes is not None and candidate.stat().st_size != size_bytes:
        raise ValueError(f"run artifact size changed: {relative}")
    if digest is not None and sha256_file(candidate) != digest:
        raise ValueError(f"run artifact bytes changed: {relative}")
    return candidate


def _ai_run_references(
    runs_root: Path,
    manifests: dict[str, _ManifestData],
    ai_manifests: dict[str, _AiManifestData],
    manifest_index: dict[tuple[str, str], tuple[str, ...]],
) -> tuple[list[StorageReference], list[ProtectedArtifact], list[str]]:
    references: list[StorageReference] = []
    artifacts: list[ProtectedArtifact] = []
    issues: list[str] = []
    for run_id, manifest in ai_manifests.items():
        source_path = manifest.manifest_path
        pipeline_run_id = manifest.pipeline_run_id
        references.append(
            StorageReference(
                source_kind="ai-run-manifest",
                source_path=source_path,
                run_id=pipeline_run_id,
                artifact_path="phases/03",
            )
        )
        pipeline = manifests.get(pipeline_run_id)
        phase03_artifacts = manifest_index.get((pipeline_run_id, "03"), ())
        if pipeline is None or not phase03_artifacts:
            issues.append(
                f"AI run {run_id} references missing completed Phase 03 in pipeline run "
                f"{pipeline_run_id}"
            )
        else:
            artifacts.extend(
                ProtectedArtifact(
                    run_id=pipeline_run_id,
                    path=artifact,
                    source_kind="ai-run-manifest",
                    source_path=source_path,
                )
                for artifact in phase03_artifacts
            )

        for binding in manifest.sessions:
            references.append(
                StorageReference(
                    source_kind="ai-run-manifest",
                    source_path=source_path,
                    run_id=binding.run_id,
                )
            )
            session = ai_manifests.get(binding.run_id)
            expected_manifest = f"{binding.run_id}/{_AI_SESSION_MANIFEST.as_posix()}"
            if (
                session is None
                or session.run_kind != "phase03-ai"
                or session.session_id != binding.session_id
                or session.manifest_sha256 != binding.manifest_sha256
                or binding.manifest_path != expected_manifest
                or session.review_package_path is None
                or binding.review_package_path != f"{binding.run_id}/{session.review_package_path}"
                or session.integrated_project_path is None
                or binding.integrated_project_path
                != f"{binding.run_id}/{session.integrated_project_path}"
            ):
                issues.append(
                    f"AI batch {run_id} session binding does not match AI run {binding.run_id}"
                )
    return references, artifacts, issues


def _read_run_manifest(path: Path, run_id: str) -> tuple[_ManifestData | None, str | None]:
    if not path.is_file() or _is_link_like(path):
        return None, f"run {run_id} has no safe readable run_manifest.json"
    try:
        data = _read_json_object(path)
    except (OSError, UnicodeError, ValueError) as exc:
        return None, f"run {run_id} manifest is invalid: {exc}"
    version = data.get("manifest_format_version")
    if version not in SUPPORTED_RUN_MANIFEST_FORMAT_VERSIONS:
        return None, f"run {run_id} manifest format is unsupported"
    if data.get("run_layout_version") != RUN_LAYOUT_VERSION:
        return None, f"run {run_id} layout is unsupported"
    if data.get("run_id") != run_id:
        return None, f"run {run_id} manifest identity does not match its directory"
    if not isinstance(data.get("dry_run"), bool):
        return None, f"run {run_id} dry-run state is malformed"
    finished = data.get("finished_at")
    error = data.get("error")
    if not isinstance(error, str):
        return None, f"run {run_id} manifest error state is malformed"
    if not isinstance(finished, str) or not finished:
        state: RunState = "incomplete"
    elif error:
        state = "failed"
    else:
        state = "complete"

    selected = data.get("selected_phases")
    raw_phases = data.get("phases")
    if (
        not isinstance(selected, list)
        or not all(isinstance(item, str) and _valid_phase_id(item) for item in selected)
        or len(selected) != len(set(selected))
        or cast(list[str], selected) != sorted(cast(list[str], selected), key=_phase_sort_key)
        or not isinstance(raw_phases, list)
    ):
        return None, f"run {run_id} phase selection is malformed"

    raw_sources = data.get("source_phases", [])
    if not isinstance(raw_sources, list):
        return None, f"run {run_id} source phase inventory is malformed"
    sources: list[SourcePhaseBinding] = []
    for item in raw_sources:
        try:
            sources.append(SourcePhaseBinding.model_validate(item))
        except ValueError:
            return None, f"run {run_id} source phase binding is malformed"
    source_ids = tuple(item.phase_id for item in sources)
    if source_ids != tuple(sorted(set(source_ids), key=_phase_sort_key)):
        return None, f"run {run_id} source phase inventory is duplicated or unordered"

    artifacts: list[tuple[str, str]] = []
    phase_hashes: list[tuple[str, str]] = []
    inventory_hashes: list[tuple[str, str]] = []
    observed_phase_ids: list[str] = []
    for phase in raw_phases:
        if not isinstance(phase, dict) or not isinstance(phase.get("phase_id"), str):
            return None, f"run {run_id} phase inventory is malformed"
        phase_id = cast(str, phase.get("phase_id"))
        if not _valid_phase_id(phase_id):
            return None, f"run {run_id} phase identity is malformed"
        if not isinstance(phase.get("status"), str) or not isinstance(phase.get("error"), str):
            return None, f"run {run_id} Phase {phase_id} state is malformed"
        observed_phase_ids.append(phase_id)
        raw_artifacts = phase.get("sealed_files")
        if not isinstance(raw_artifacts, list):
            return None, f"run {run_id} artifact inventory is malformed"
        try:
            sealed = tuple(RunOutputArtifact.model_validate(item) for item in raw_artifacts)
        except ValueError:
            return None, f"run {run_id} artifact inventory is malformed"
        if len({item.path for item in sealed}) != len(sealed) or any(
            tuple(Path(item.path).parts[:2]) != ("phases", phase_id) for item in sealed
        ):
            return None, f"run {run_id} artifact inventory is inconsistent"
        for artifact in sealed:
            relative = artifact.path
            if not _safe_run_relative(relative, run_id=None):
                return None, f"run {run_id} artifact path is unsafe"
            artifacts.append((phase_id, relative))
        phase_hashes.append((phase_id, _json_sha256(phase)))
        inventory_hashes.append(
            (
                phase_id,
                _json_sha256([item.model_dump(mode="json") for item in sealed]),
            )
        )
    if observed_phase_ids != selected[: len(observed_phase_ids)]:
        return None, f"run {run_id} phase inventory is not an ordered selection prefix"
    return (
        _ManifestData(
            run_id=run_id,
            state=state,
            manifest_sha256=sha256_file(path),
            source_phases=tuple(sources),
            phase_sha256=tuple(phase_hashes),
            phase_inventory_sha256=tuple(inventory_hashes),
            phase_artifacts=tuple(artifacts),
        ),
        None,
    )


def _current_view_references(
    root: Path,
    manifests: dict[str, _ManifestData],
) -> tuple[list[StorageReference], list[str]]:
    path = root / CURRENT_VIEW_FILENAME
    if not path.exists():
        if root.exists() and not _snapshot_tree(root).usage.empty:
            return [], [f"current root has content but no {CURRENT_VIEW_FILENAME}"]
        return [], []
    try:
        data = _read_json_object(path)
    except (OSError, UnicodeError, ValueError) as exc:
        return [], [f"current-view record is invalid: {exc}"]
    phases = data.get("phases")
    if data.get("format_version") not in SUPPORTED_CURRENT_VIEW_FORMAT_VERSIONS:
        return [], ["current-view format is unsupported"]
    if not isinstance(phases, dict) or not phases:
        return [], ["current-view phase inventory is malformed"]
    references: list[StorageReference] = []
    nodes: dict[str, tuple[str, dict[str, str]]] = {}
    for phase_id, raw in phases.items():
        if (
            not isinstance(phase_id, str)
            or not _valid_phase_id(phase_id)
            or not isinstance(raw, dict)
        ):
            return [], ["current-view phase binding is malformed"]
        run_id = raw.get("run_id")
        inventory_sha256 = raw.get("artifact_inventory_sha256")
        if (
            not isinstance(run_id, str)
            or not isinstance(inventory_sha256, str)
            or len(inventory_sha256) != 64
            or any(character not in "0123456789abcdef" for character in inventory_sha256)
        ):
            return [], ["current-view run identity is malformed"]
        try:
            validate_run_id(run_id)
        except (RuntimeError, ValueError):
            return [], ["current-view run identity is unsafe"]
        references.append(
            StorageReference(
                source_kind="current-view",
                source_path=path,
                run_id=run_id,
                artifact_path=f"phases/{phase_id}",
            )
        )
        predecessors = raw.get("predecessors", {})
        if not isinstance(predecessors, dict):
            return [], ["current-view predecessor bindings are malformed"]
        for predecessor_id, predecessor_run_id in predecessors.items():
            if (
                not isinstance(predecessor_id, str)
                or not _valid_phase_id(predecessor_id)
                or not isinstance(predecessor_run_id, str)
            ):
                return [], ["current-view predecessor binding is malformed"]
            try:
                validate_run_id(predecessor_run_id)
            except (RuntimeError, ValueError):
                return [], ["current-view predecessor run identity is unsafe"]
            references.append(
                StorageReference(
                    source_kind="current-view",
                    source_path=path,
                    run_id=predecessor_run_id,
                    artifact_path=f"phases/{predecessor_id}",
                )
            )
        source_manifest = manifests.get(run_id)
        if source_manifest is None:
            return [], [f"current-view Phase {phase_id} source run is missing: {run_id}"]
        expected_inventory = dict(source_manifest.phase_inventory_sha256).get(phase_id)
        if expected_inventory != inventory_sha256:
            return [], [
                f"current-view Phase {phase_id} artifact identity does not match run {run_id}"
            ]
        nodes[phase_id] = (run_id, cast(dict[str, str], predecessors))
    for phase_id, (_run_id, predecessors) in nodes.items():
        for predecessor_id, source_run_id in predecessors.items():
            active = nodes.get(predecessor_id)
            if active is not None and active[0] != source_run_id:
                return [], [
                    f"current-view Phase {phase_id} predecessor {predecessor_id} is incoherent"
                ]
    return references, []


def _results_references(
    root: Path,
    manifests: dict[str, _ManifestData],
    owned_run_ids: Collection[str],
    runs_root: Path,
) -> tuple[list[StorageReference], list[ProtectedArtifact], list[str]]:
    if not root.exists():
        return [], [], []
    summaries, discovery_issues = _named_files(root, RESULTS_SUMMARY_NAME)
    if discovery_issues:
        return [], [], list(discovery_issues)
    if not summaries and not _snapshot_tree(root).usage.empty:
        return [], [], [f"results root has content but no {RESULTS_SUMMARY_NAME}"]
    references: list[StorageReference] = []
    artifacts: list[ProtectedArtifact] = []
    issues: list[str] = []
    for summary in summaries:
        try:
            data = _read_json_object(summary)
            manifest = ResultsViewManifest.model_validate(data)
        except (OSError, UnicodeError, ValueError) as exc:
            issues.append(f"results summary is invalid at {summary}: {exc}")
            continue
        run_ids: set[str] = set()
        top_run_id = manifest.source_run_id
        run_ids.add(top_run_id)
        for phase in manifest.phases:
            run_ids.add(phase.source_run_id)
        file_runs: list[str] = []
        for item in manifest.files:
            run_id = item.source_run_id
            if run_id is None:
                # Results-view 1.1/1.2 did not carry the field, but materialization already
                # prefixed every source path with its exact run. Recover that owner for the
                # compatibility window, including AI runs that differ from the pipeline phase.
                parts = Path(item.source_path).parts
                run_id = parts[0] if parts else ""
            file_runs.append(run_id)
            run_ids.add(run_id)
        try:
            for run_id in run_ids:
                validate_run_id(run_id)
        except (RuntimeError, ValueError):
            issues.append(f"results run identity is unsafe at {summary}")
            continue
        missing_run_ids = sorted(run_ids - set(owned_run_ids))
        if missing_run_ids:
            issues.append(
                f"results view references missing owned runs at {summary}: {missing_run_ids}"
            )
            continue
        references.extend(
            StorageReference(
                source_kind="results-view",
                source_path=summary,
                run_id=run_id,
            )
            for run_id in sorted(run_ids)
        )
        source_manifest = manifests.get(top_run_id)
        if (
            source_manifest is None
            or source_manifest.manifest_sha256 != manifest.source_run_manifest_sha256
        ):
            issues.append(f"results source manifest identity does not match at {summary}")
            continue
        invalid_phase = next(
            (
                phase
                for phase in manifest.phases
                if phase.source_run_id not in manifests
                or phase.phase_id not in dict(manifests[phase.source_run_id].phase_sha256)
            ),
            None,
        )
        if invalid_phase is not None:
            issues.append(
                f"results Phase {invalid_phase.phase_id} source run is incomplete or not a "
                f"pipeline run at {summary}: {invalid_phase.source_run_id}"
            )
            continue
        malformed = False
        for item, run_id in zip(manifest.files, file_runs, strict=True):
            source_path = item.source_path
            normalized = _source_path_for_run(source_path, run_id)
            if normalized is None:
                issues.append(f"results source path is unsafe at {summary}: {source_path}")
                malformed = True
                break
            try:
                _require_bound_run_file(
                    runs_root / run_id,
                    normalized,
                    digest=item.source_sha256,
                    size_bytes=item.source_size_bytes,
                )
            except (OSError, ValueError) as exc:
                issues.append(f"results source artifact is invalid at {summary}: {exc}")
                malformed = True
                break
            artifacts.append(
                ProtectedArtifact(
                    run_id=run_id,
                    path=normalized,
                    source_kind="results-view",
                    source_path=summary,
                )
            )
        if malformed:
            continue
    return references, artifacts, issues


def _evidence_references(
    root: Path,
) -> tuple[list[StorageReference], list[ProtectedArtifact], list[str]]:
    """Protect every run named by an immutable evidence package.

    Evidence packages remain authoritative even when their append-only catalogue is behind.
    A present but malformed package or catalogue fails closed because cleanup cannot then prove
    that it discovered every durable run reference.
    """

    if not root.exists():
        return [], [], []
    manifests, discovery_issues = _named_files(
        root,
        EVIDENCE_MANIFEST_FILENAME,
        description="evidence authority",
    )
    if discovery_issues:
        return [], [], list(discovery_issues)

    references: list[StorageReference] = []
    artifacts: list[ProtectedArtifact] = []
    issues: list[str] = []
    discovered_ids: set[str] = set()
    for path in manifests:
        try:
            if path.parent.parent.resolve(strict=False) != root.resolve(strict=False):
                raise ValueError("package is not a direct child of the evidence root")
            data = _read_json_object(path)
            manifest = EvidenceManifest.model_validate(data)
            if path.parent.name != manifest.manifest_id:
                raise ValueError("manifest identity does not match its package directory")
            if manifest.manifest_id in discovered_ids:
                raise ValueError("manifest identity is duplicated")
            discovered_ids.add(manifest.manifest_id)
        except (OSError, UnicodeError, ValueError) as exc:
            issues.append(f"evidence manifest is invalid at {path}: {exc}")
            continue

        for record in manifest.records:
            if record.source_kind is EvidenceSourceKind.LOCAL_INTAKE:
                continue
            source = StorageReference(
                source_kind="evidence-authority",
                source_path=path,
                run_id=record.source_run_id,
                artifact_path=record.artifact_path,
            )
            references.append(source)
            artifacts.extend(
                (
                    ProtectedArtifact(
                        run_id=record.source_run_id,
                        path=record.source_authority_path,
                        source_kind="evidence-authority",
                        source_path=path,
                    ),
                    ProtectedArtifact(
                        run_id=record.source_run_id,
                        path=record.artifact_path,
                        source_kind="evidence-authority",
                        source_path=path,
                    ),
                )
            )

    catalog = root / EVIDENCE_CATALOG_FILENAME
    if catalog.exists():
        try:
            if not catalog.is_file() or _is_link_like(catalog):
                raise ValueError("catalog is not a safe regular file")
            entries = tuple(
                EvidenceCatalogEntry.model_validate(
                    json.loads(line, object_pairs_hook=_unique_json_object)
                )
                for line in catalog.read_text(encoding="utf-8").splitlines()
                if line.strip()
            )
            previous: str | None = None
            catalog_ids: set[str] = set()
            for entry in entries:
                if entry.previous_entry_sha256 != previous:
                    raise ValueError("catalog hash chain is invalid")
                if entry.manifest_id in catalog_ids:
                    raise ValueError("catalog contains a duplicate manifest identity")
                if entry.manifest_id not in discovered_ids:
                    raise ValueError(
                        f"catalog references missing manifest package {entry.manifest_id}"
                    )
                catalog_ids.add(entry.manifest_id)
                previous = entry.entry_id
        except (OSError, UnicodeError, ValueError) as exc:
            issues.append(f"evidence authority catalog is invalid at {catalog}: {exc}")

    return references, artifacts, issues


def _execution_lock_references(
    runs_root: Path,
) -> tuple[list[StorageReference], list[str]]:
    path = runs_root / ".pipeline.lock"
    if not path.exists():
        return [], []
    if not path.is_file() or _is_link_like(path):
        return [], ["pipeline execution lock is unsafe"]
    try:
        data = _read_json_object(path)
        run_id = data.get("run_id")
        if not isinstance(run_id, str):
            raise ValueError("run_id is missing")
        validate_run_id(run_id)
    except (OSError, UnicodeError, ValueError, RuntimeError) as exc:
        return [], [f"pipeline execution lock is invalid: {exc}"]
    return [StorageReference("execution-lock", path, run_id)], []


def _gc_target(entry: RunStorageEntry, kind: TargetKind, reason: str) -> StorageGcTarget:
    usage = entry.usage if kind == "run" else entry.staging_usage
    relative = entry.run_id if kind == "run" else f"{entry.run_id}/staging"
    return StorageGcTarget(
        target_id=f"{kind}:{entry.run_id}",
        kind=kind,
        run_id=entry.run_id,
        relative_path=relative,
        reason=reason,
        size_bytes=usage.size_bytes,
        file_count=usage.file_count,
        directory_count=usage.directory_count,
        snapshot_sha256=usage.snapshot_sha256,
    )


def _validate_fresh_target(
    target: StorageGcTarget,
    audit: StorageAudit,
    runs: dict[str, RunStorageEntry],
) -> None:
    entry = runs.get(target.run_id)
    if entry is None:
        raise StorageMaintenanceError(f"cleanup target no longer exists: {target.target_id}")
    if target.kind == "run" and target.run_id in audit.protected_run_ids:
        raise StorageMaintenanceError(f"cleanup target is now referenced: {target.target_id}")
    usage = entry.usage if target.kind == "run" else entry.staging_usage
    if not usage.safe or usage.snapshot_sha256 != target.snapshot_sha256:
        raise StorageMaintenanceError(f"cleanup target changed after planning: {target.target_id}")
    _exact_target_path(audit.roots, target)


def _exact_target_path(roots: StorageMaintenanceRoots, target: StorageGcTarget) -> Path:
    try:
        validate_run_id(target.run_id)
    except (RuntimeError, ValueError) as exc:
        raise StorageMaintenanceError("cleanup target has an unsafe run identity") from exc
    expected_relative = target.run_id if target.kind == "run" else f"{target.run_id}/staging"
    if (
        target.relative_path != expected_relative
        or target.target_id != f"{target.kind}:{target.run_id}"
    ):
        raise StorageMaintenanceError("cleanup target path does not match its identity")
    candidate = (roots.runs_root / Path(expected_relative)).absolute()
    if has_symlink_component(candidate) or _is_link_like(candidate):
        raise StorageMaintenanceError(f"cleanup target uses a link or junction: {candidate}")
    try:
        candidate.resolve(strict=True).relative_to(roots.runs_root.resolve(strict=True))
    except (OSError, ValueError) as exc:
        raise StorageMaintenanceError(f"cleanup target escapes the runs root: {candidate}") from exc
    if not candidate.is_dir():
        raise StorageMaintenanceError(f"cleanup target is not a directory: {candidate}")
    return candidate


def _reject_nested_targets(targets: Iterable[StorageGcTarget]) -> None:
    selected = {(target.run_id, target.kind) for target in targets}
    if any((run_id, "staging") in selected for run_id, kind in selected if kind == "run"):
        raise StorageMaintenanceError("a run and its staging directory cannot be selected together")


def _plan_identity(
    roots: StorageMaintenanceRoots,
    audit_id: str,
    targets: tuple[StorageGcTarget, ...],
) -> str:
    return _json_sha256(
        {
            "roots": [
                str(roots.runs_root),
                str(roots.current_root),
                str(roots.results_root),
                str(roots.evidence_root),
            ],
            "audit_id": audit_id,
            "targets": [
                [
                    target.target_id,
                    target.kind,
                    target.run_id,
                    target.relative_path,
                    target.size_bytes,
                    target.file_count,
                    target.directory_count,
                    target.snapshot_sha256,
                ]
                for target in targets
            ],
        }
    )


def _snapshot_tree(root: Path) -> _TreeSnapshot:
    root = Path(root).absolute()
    digest = hashlib.sha256()
    if not root.exists():
        digest.update(b"missing\0")
        return _TreeSnapshot(TreeUsage(False, 0, 0, 0, 0, 0, digest.hexdigest()), ())
    if _is_link_like(root) or not root.is_dir():
        digest.update(b"unsafe-root\0")
        issue = f"storage tree root is unsafe: {root}"
        return _TreeSnapshot(TreeUsage(True, 0, 0, 0, 1, 1, digest.hexdigest()), (issue,))

    size_bytes = 0
    file_count = 0
    directory_count = 0
    unsafe_count = 0
    issues: list[str] = []
    stack: list[tuple[Path, Path]] = [(root, Path())]
    while stack:
        directory, relative_root = stack.pop()
        try:
            with os.scandir(directory) as stream:
                entries = sorted(stream, key=lambda item: item.name.casefold())
        except OSError as exc:
            issues.append(f"cannot scan storage tree {directory}: {exc}")
            continue
        for entry in entries:
            relative = relative_root / entry.name
            portable = relative.as_posix()
            try:
                metadata = entry.stat(follow_symlinks=False)
                reparse = bool(
                    getattr(metadata, "st_file_attributes", 0)
                    & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
                )
                if entry.is_symlink() or reparse:
                    kind = "link"
                    unsafe_count += 1
                elif entry.is_dir(follow_symlinks=False):
                    kind = "directory"
                    directory_count += 1
                    stack.append((Path(entry.path), relative))
                elif entry.is_file(follow_symlinks=False):
                    kind = "file"
                    file_count += 1
                    size_bytes += metadata.st_size
                else:
                    kind = "special"
                    unsafe_count += 1
                digest.update(
                    f"{portable}\0{kind}\0{metadata.st_size}\0{metadata.st_mtime_ns}\0".encode(
                        "utf-8", errors="surrogateescape"
                    )
                )
            except OSError as exc:
                issues.append(f"cannot inspect storage entry {entry.path}: {exc}")
    usage = TreeUsage(
        exists=True,
        size_bytes=size_bytes,
        file_count=file_count,
        directory_count=directory_count,
        unsafe_entry_count=unsafe_count,
        error_count=len(issues),
        snapshot_sha256=digest.hexdigest(),
    )
    if unsafe_count:
        issues.append(
            f"storage tree contains {unsafe_count} link, junction, or special entries: {root}"
        )
        usage = TreeUsage(
            exists=usage.exists,
            size_bytes=usage.size_bytes,
            file_count=usage.file_count,
            directory_count=usage.directory_count,
            unsafe_entry_count=usage.unsafe_entry_count,
            error_count=len(issues),
            snapshot_sha256=usage.snapshot_sha256,
        )
    return _TreeSnapshot(usage, tuple(issues))


def _named_files(
    root: Path,
    name: str,
    *,
    description: str = "results directory",
) -> tuple[tuple[Path, ...], tuple[str, ...]]:
    found: list[Path] = []
    issues: list[str] = []
    stack = [root]
    while stack:
        directory = stack.pop()
        try:
            with os.scandir(directory) as stream:
                entries = sorted(stream, key=lambda item: item.name.casefold())
        except OSError as exc:
            issues.append(f"cannot scan {description} {directory}: {exc}")
            continue
        for entry in entries:
            path = Path(entry.path)
            try:
                if entry.is_symlink() or _is_link_like(path):
                    issues.append(f"{description} contains a link or junction: {path}")
                elif entry.is_dir(follow_symlinks=False):
                    stack.append(path)
                elif entry.is_file(follow_symlinks=False) and entry.name == name:
                    found.append(path.absolute())
            except OSError as exc:
                issues.append(f"cannot inspect {description} entry {path}: {exc}")
    return tuple(sorted(found)), tuple(issues)


def _read_json_object(path: Path) -> dict[str, object]:
    data = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_unique_json_object)
    if not isinstance(data, dict):
        raise ValueError("JSON root must be an object")
    return cast(dict[str, object], data)


def _unique_json_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    value: dict[str, object] = {}
    for key, item in pairs:
        if key in value:
            raise ValueError(f"duplicate JSON key: {key}")
        value[key] = item
    return value


def _source_path_for_run(source_path: str, run_id: str) -> str | None:
    path = Path(source_path)
    if (
        path.is_absolute()
        or len(path.parts) < 2
        or path.parts[0] != run_id
        or any(part in {"", ".", ".."} for part in path.parts)
    ):
        return None
    parts = path.parts[1:]
    normalized = Path(*parts).as_posix()
    return normalized if _safe_run_relative(normalized, run_id=None) else None


def _safe_run_relative(value: str, *, run_id: str | None) -> bool:
    path = Path(value)
    if path.is_absolute() or not path.parts or any(part in {"", ".", ".."} for part in path.parts):
        return False
    return run_id is None or path.parts[0] == run_id


def _valid_phase_id(value: str) -> bool:
    return len(value) == 2 and value.isdigit() and (0 <= int(value) <= 11 or value == "99")


def _phase_sort_key(value: str) -> int:
    return int(value)


def _is_link_like(path: Path) -> bool:
    try:
        if path.is_symlink():
            return True
        is_junction = getattr(os.path, "isjunction", None)
        return bool(is_junction is not None and is_junction(path))
    except OSError:
        return True


def _json_sha256(value: object) -> str:
    payload = json.dumps(value, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()
