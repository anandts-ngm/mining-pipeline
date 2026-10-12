"""Run-isolated staging, sealing, locking, and exact predecessor bindings."""

from __future__ import annotations

import json
import os
import re
import uuid
from collections.abc import Collection, Iterable, Mapping
from contextlib import AbstractContextManager, suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Final, cast

from mining_pipeline.core.datasets import paths
from mining_pipeline.core.datasets.run_artifacts import (
    ArtifactSealError,
    RunOutputArtifact,
    has_symlink_component,
    is_publishable_relative,
    require_regular_file_under,
    seal_output_artifacts,
    sha256_file,
)
from mining_pipeline.core.datasets.run_records import (
    RunStorageError,
    SourcePhaseBinding,
    _validate_phase_id,
    validate_run_id,
)
from mining_pipeline.core.execution_policy import ExecutionMode
from mining_pipeline.engine.input_snapshot import InputHashCache, InputSnapshotError

RUN_MANIFEST_FORMAT_VERSION: Final[str] = "4.0.0"
SUPPORTED_RUN_MANIFEST_FORMAT_VERSIONS: Final[frozenset[str]] = frozenset(
    {"2.0.0", "2.1.0", "2.2.0", "2.3.0", "3.0.0", "4.0.0"}
)
POLICY_BOUND_RUN_MANIFEST_FORMAT_VERSIONS: Final[frozenset[str]] = frozenset(
    {"2.2.0", "2.3.0", "3.0.0", "4.0.0"}
)
RUN_LAYOUT_VERSION: Final[str] = "run-isolated-v1"

_V3_EXECUTION_STATUSES = frozenset({"complete", "failed"})
_V3_EVIDENCE_STATUSES = frozenset({"complete", "data_gap", "invalid"})
_V3_COMPLETE_PHASE_STATUSES = frozenset({"ok", "dry-run", "stub"})
_V3_FAILED_PHASE_STATUSES = frozenset({"qaqc-failed", "error", "not-implemented"})
_INGEST_FAILURE_FIELDS = frozenset({"source", "input_kind", "stage", "layer", "error"})


class ExecutionLockError(RunStorageError):
    """Raised when another process owns the project execution lock."""


def validate_v3_phase_outcome_record(value: Mapping[str, object]) -> None:
    """Validate the execution/evidence state added by the v3 run contract."""

    execution_status = value.get("execution_status")
    evidence_status = value.get("evidence_status")
    advance_allowed = value.get("advance_allowed")
    status = value.get("status")
    error = value.get("error")
    qaqc_passed = value.get("qaqc_passed")
    qaqc_pending = value.get("qaqc_pending")
    pending_count = value.get("pending_human_review_or_qaqc_count")
    gate = value.get("gate")
    failures = value.get("ingest_failures")
    if execution_status not in _V3_EXECUTION_STATUSES:
        raise ValueError("execution_status is invalid")
    if evidence_status not in _V3_EVIDENCE_STATUSES:
        raise ValueError("evidence_status is invalid")
    if not isinstance(advance_allowed, bool):
        raise ValueError("advance_allowed is invalid")
    if not isinstance(status, str) or not isinstance(error, str):
        raise ValueError("phase status is invalid")
    if not isinstance(qaqc_passed, bool) or not isinstance(qaqc_pending, bool):
        raise ValueError("QA/QC state is invalid")
    if not isinstance(pending_count, int) or isinstance(pending_count, bool) or pending_count < 0:
        raise ValueError("pending count is invalid")
    if qaqc_pending is not (pending_count > 0):
        raise ValueError("pending count contradicts QA/QC state")
    if not isinstance(gate, dict):
        raise ValueError("gate is invalid")
    gate_status = gate.get("status")
    overridden = gate.get("overridden")
    provisional = gate.get("provisional")
    if gate_status not in {"", "go", "no-go", "blocked"}:
        raise ValueError("gate status is invalid")
    if not isinstance(overridden, bool) or not isinstance(provisional, bool):
        raise ValueError("gate flags are invalid")
    if advance_allowed is not (gate_status == "go" or overridden):
        raise ValueError("advance_allowed contradicts the gate")
    if execution_status == "complete":
        if status not in _V3_COMPLETE_PHASE_STATUSES or error:
            raise ValueError("completed execution contradicts phase status")
    elif status not in _V3_FAILED_PHASE_STATUSES:
        raise ValueError("failed execution contradicts phase status")
    if execution_status == "failed" and (evidence_status != "invalid" or advance_allowed):
        raise ValueError("failed execution cannot claim valid or advancing evidence")
    if evidence_status == "complete" and (not qaqc_passed or qaqc_pending):
        raise ValueError("complete evidence contradicts QA/QC state")
    if evidence_status == "invalid" and execution_status == "complete" and qaqc_passed:
        raise ValueError("invalid evidence contradicts a passing completed execution")
    if not isinstance(failures, list):
        raise ValueError("ingest_failures is invalid")
    for failure in failures:
        if not isinstance(failure, dict) or set(failure) != _INGEST_FAILURE_FIELDS:
            raise ValueError("ingest failure record is invalid")
        failure_record = cast(dict[str, object], failure)
        if not all(
            isinstance(failure_record[field], str) and bool(failure_record[field])
            for field in ("source", "input_kind", "stage", "error")
        ) or not (failure_record["layer"] is None or isinstance(failure_record["layer"], str)):
            raise ValueError("ingest failure record is invalid")
    if failures and evidence_status == "complete":
        raise ValueError("complete evidence cannot contain ingest failures")
    if evidence_status == "data_gap" and (not qaqc_passed or not (qaqc_pending or failures)):
        raise ValueError("data-gap evidence contradicts QA/QC or ingestion state")


@dataclass(frozen=True)
class ResolvedSourcePhase:
    """One strictly validated source phase and its immutable run-local directory."""

    binding: SourcePhaseBinding
    phase_dir: Path
    output_artifacts: tuple[RunOutputArtifact, ...]
    sealed_files: tuple[RunOutputArtifact, ...]
    gate_status: str
    gate_provisional: bool
    execution_mode: ExecutionMode
    qaqc_pending: bool = False
    #: The source phase's complete recorded outcome, so consumers need not re-read its run.
    phase_record: Mapping[str, object] = field(default_factory=dict)


def generate_run_id(*, now: datetime | None = None, entropy: str | None = None) -> str:
    """Return a UUIDv7 run identity without requiring Python 3.14.

    The UUID carries a 48-bit Unix-millisecond timestamp and 74 random bits. This preserves time
    sorting and same-second uniqueness while keeping Windows execution paths materially shorter.
    """

    instant = (now or datetime.now(UTC)).astimezone(UTC)
    suffix = entropy or uuid.uuid4().hex
    if re.fullmatch(r"[0-9a-f]{32}", suffix) is None:
        raise ValueError("run ID entropy must be 32 lowercase hexadecimal characters")
    random_bits = int(suffix, 16)
    timestamp_ms = int(instant.timestamp() * 1000) & ((1 << 48) - 1)
    value = timestamp_ms << 80
    value |= 0x7 << 76
    value |= (random_bits & 0xFFF) << 64
    value |= 0b10 << 62
    value |= (random_bits >> 12) & ((1 << 62) - 1)
    return str(uuid.UUID(int=value))


def validate_execution_roots(raw_root: Path, output_root: Path, runs_root: Path) -> None:
    """Reject symlinked or overlapping raw, compatibility, and execution roots."""

    roots = {
        "raw root": Path(raw_root).absolute(),
        "compatibility output root": Path(output_root).absolute(),
        "runs root": Path(runs_root).absolute(),
    }
    for name, root in roots.items():
        if has_symlink_component(root):
            raise RunStorageError(f"{name} must not use a symlink: {root}")
        roots[name] = root.resolve(strict=False)
    items = list(roots.items())
    for index, (left_name, left) in enumerate(items):
        for right_name, right in items[index + 1 :]:
            if left == right or left in right.parents or right in left.parents:
                raise RunStorageError(
                    f"{left_name} and {right_name} must not overlap: {left} ; {right}"
                )


@dataclass(frozen=True)
class RunLayout:
    """Canonical filesystem layout for one execution."""

    runs_root: Path
    run_id: str

    def __post_init__(self) -> None:
        validate_run_id(self.run_id)

    @property
    def run_dir(self) -> Path:
        return self.runs_root / self.run_id

    @property
    def manifest_path(self) -> Path:
        return self.run_dir / "run_manifest.json"

    @property
    def logs_dir(self) -> Path:
        return self.run_dir / "logs"

    @property
    def log_path(self) -> Path:
        return self.logs_dir / "run.log"

    @property
    def staging_root(self) -> Path:
        return self.run_dir / "staging"

    @property
    def phases_root(self) -> Path:
        return self.run_dir / "phases"

    def staging_phase(self, phase_id: str) -> Path:
        _validate_phase_id(phase_id)
        return self.staging_root / phase_id

    def sealed_phase(self, phase_id: str) -> Path:
        _validate_phase_id(phase_id)
        return self.phases_root / phase_id

    def initialize(self, *, resume: bool = False) -> None:
        root = self.run_dir.absolute()
        if has_symlink_component(root):
            raise RunStorageError(f"run directory must not use a symlink: {root}")
        if root.exists() and not resume:
            raise RunStorageError(f"run directory already exists: {root}")
        if resume and not root.is_dir():
            raise RunStorageError(f"run directory does not exist for resume: {root}")
        for child in (self.logs_dir, self.staging_root, self.phases_root):
            if child.exists() and (child.is_symlink() or has_symlink_component(child)):
                raise RunStorageError(f"run layout must not use a symlink: {child}")
        self.logs_dir.mkdir(parents=True, exist_ok=resume)
        self.staging_root.mkdir(parents=True, exist_ok=resume)
        self.phases_root.mkdir(parents=True, exist_ok=resume)


class ProjectExecutionLock(AbstractContextManager["ProjectExecutionLock"]):
    """Exclusive, fail-closed project execution lock based on atomic file creation."""

    def __init__(self, runs_root: Path, run_id: str) -> None:
        self.runs_root = Path(runs_root).absolute()
        self.run_id = validate_run_id(run_id)
        self.path = self.runs_root / ".pipeline.lock"
        self._owned = False

    def __enter__(self) -> ProjectExecutionLock:
        if has_symlink_component(self.runs_root):
            raise ExecutionLockError(f"runs root must not use a symlink: {self.runs_root}")
        self.runs_root.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(
            {
                "run_id": self.run_id,
                "pid": os.getpid(),
                "acquired_at": datetime.now(UTC).isoformat(),
            },
            sort_keys=True,
        ).encode("utf-8")
        try:
            descriptor = os.open(
                self.path,
                os.O_CREAT | os.O_EXCL | os.O_WRONLY,
            )
        except FileExistsError as exc:
            owner = "unknown"
            with suppress(OSError):
                owner = self.path.read_text(encoding="utf-8")
            raise ExecutionLockError(
                "another pipeline run owns the project execution lock: "
                f"{owner}. If that process was terminated, verify its recorded PID is no longer "
                f"running, then remove only this stale lock file before retrying: {self.path}"
            ) from exc
        try:
            os.write(descriptor, payload)
        finally:
            os.close(descriptor)
        self._owned = True
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        del exc_type, exc, traceback
        if self._owned:
            with suppress(FileNotFoundError):
                self.path.unlink()
            self._owned = False


def prepare_staging_phase(layout: RunLayout, phase_id: str) -> Path:
    """Create one empty staging directory; existing content is never reused."""

    stage = layout.staging_phase(phase_id)
    sealed = layout.sealed_phase(phase_id)
    if stage.exists():
        raise RunStorageError(
            f"partial phase staging already exists and will not be reused: {stage}"
        )
    if sealed.exists():
        raise RunStorageError(f"sealed phase already exists: {sealed}")
    stage.mkdir(parents=True)
    return stage


def seal_and_finalize_phase(
    layout: RunLayout,
    phase_id: str,
    outputs: Iterable[Path],
    *,
    working_copy_dirs: Collection[str] = (),
) -> tuple[
    tuple[Path, ...],
    tuple[RunOutputArtifact, ...],
    tuple[RunOutputArtifact, ...],
]:
    """Seal completed declared outputs, then atomically move staging into ``phases/NN``."""

    stage = layout.staging_phase(phase_id)
    sealed = layout.sealed_phase(phase_id)
    if not stage.is_dir() or stage.is_symlink() or has_symlink_component(stage):
        raise RunStorageError(f"phase staging directory is missing or unsafe: {stage}")
    if sealed.exists() or sealed.is_symlink():
        raise RunStorageError(f"sealed phase destination already exists: {sealed}")
    declared = tuple(Path(value) for value in outputs)
    declared_publishable: set[str] = set()
    for output in declared:
        try:
            candidate = require_regular_file_under(stage, output, description="phase output")
        except ArtifactSealError as exc:
            raise RunStorageError(str(exc)) from exc
        relative = candidate.relative_to(stage.resolve())
        if is_publishable_relative(relative, extra=working_copy_dirs):
            declared_publishable.add(relative.as_posix())
    discovered_publishable: set[str] = set()
    for candidate in paths.iter_tree_paths(stage):
        access_candidate = paths.accessible_path(candidate)
        if access_candidate.is_symlink():
            raise RunStorageError(f"phase staging contains a symlink: {candidate}")
        if access_candidate.is_file():
            relative = candidate.relative_to(stage)
            if is_publishable_relative(relative, extra=working_copy_dirs):
                discovered_publishable.add(relative.as_posix())
    if declared_publishable != discovered_publishable:
        missing = sorted(discovered_publishable - declared_publishable)
        extra = sorted(declared_publishable - discovered_publishable)
        raise RunStorageError(
            "phase publishable output inventory is incomplete "
            f"(unrecorded={missing}, missing={extra})"
        )
    try:
        stage_artifacts = seal_output_artifacts(stage, declared)
    except ArtifactSealError as exc:
        raise RunStorageError(str(exc)) from exc
    relative_outputs: list[Path] = []
    for output in declared:
        try:
            candidate = require_regular_file_under(stage, output, description="phase output")
            relative_outputs.append(candidate.relative_to(stage.resolve()))
        except ArtifactSealError as exc:
            raise RunStorageError(str(exc)) from exc
    sealed.parent.mkdir(parents=True, exist_ok=True)
    sealed_files = tuple(
        RunOutputArtifact(
            path=(Path("phases") / phase_id / candidate.relative_to(stage)).as_posix(),
            sha256=sha256_file(candidate),
            size_bytes=paths.accessible_path(candidate).stat().st_size,
        )
        for candidate in paths.iter_file_paths(stage)
    )
    os.replace(stage, sealed)
    finalized_outputs = tuple(sealed / relative for relative in relative_outputs)
    artifacts = tuple(
        RunOutputArtifact(
            path=(Path("phases") / phase_id / Path(artifact.path)).as_posix(),
            sha256=artifact.sha256,
            size_bytes=artifact.size_bytes,
        )
        for artifact in stage_artifacts
    )
    verify_sealed_artifacts(layout, sealed_files)
    return finalized_outputs, artifacts, sealed_files


def _content_sha256(path: Path, cache: InputHashCache | None) -> str:
    if cache is None:
        return sha256_file(path)
    try:
        return cache.sha256(path)[0]
    except InputSnapshotError as exc:
        raise RunStorageError(str(exc)) from exc


def verify_sealed_artifacts(
    layout: RunLayout,
    artifacts: Iterable[RunOutputArtifact],
    *,
    cache: InputHashCache | None = None,
) -> None:
    """Fail if any run-sealed artifact is missing, unsafe, or byte-mutated.

    ``cache`` reuses a content hash only while the file's size, timestamps and identity are
    unchanged, and only where the platform makes those a trustworthy change signal, so repeated
    checks within one execution still detect every rewrite.
    """

    seen: set[str] = set()
    phases: dict[str, set[str]] = {}
    for artifact in artifacts:
        if artifact.path in seen:
            raise RunStorageError(f"sealed artifact path is duplicated: {artifact.path}")
        seen.add(artifact.path)
        parts = Path(artifact.path).parts
        if len(parts) < 3 or parts[0] != "phases":
            raise RunStorageError(f"sealed artifact path is not run-local: {artifact.path}")
        _validate_phase_id(parts[1])
        phases.setdefault(parts[1], set()).add(artifact.path)
        try:
            path = require_regular_file_under(
                layout.run_dir,
                layout.run_dir / Path(artifact.path),
                description="sealed run artifact",
            )
        except ArtifactSealError as exc:
            raise RunStorageError(str(exc)) from exc
        if (
            paths.accessible_path(path).stat().st_size != artifact.size_bytes
            or _content_sha256(path, cache) != artifact.sha256
        ):
            raise RunStorageError(f"sealed run artifact changed: {artifact.path}")
    for phase_id, expected in phases.items():
        root = layout.sealed_phase(phase_id)
        observed: set[str] = set()
        for path in paths.iter_tree_paths(root):
            access_path = paths.accessible_path(path)
            if access_path.is_symlink():
                raise RunStorageError(f"sealed phase contains a symlink: {path}")
            if access_path.is_file():
                observed.add(path.relative_to(layout.run_dir).as_posix())
        if observed != expected:
            raise RunStorageError(
                f"sealed Phase {phase_id} file inventory changed "
                f"(added={sorted(observed - expected)}, missing={sorted(expected - observed)})"
            )


def resolve_source_phase(
    runs_root: Path,
    phase_id: str,
    source_run_id: str,
    *,
    require_advance: bool,
    require_qaqc_passed: bool = True,
    accepted_workflows: Collection[str] = (),
    cache: InputHashCache | None = None,
) -> ResolvedSourcePhase:
    """Resolve a predecessor through the same reader used by resume, inspect and export.

    Only the selected phase's seal is hashed. Its sibling phases are not inputs to the consumer,
    so drift there must neither cost a full re-hash nor hide this phase's evidence.

    A scientific operation seals its own results under its owning phase's number. Those files
    are not that numbered phase's products, so an operation run resolves only for a consumer
    that names the operation in ``accepted_workflows``.
    """
    from mining_pipeline.engine.storage.run_manifest import load_run_manifest

    _validate_phase_id(phase_id)
    layout = RunLayout(Path(runs_root).absolute(), validate_run_id(source_run_id))
    try:
        manifest_sha256 = sha256_file(layout.manifest_path)
    except OSError as exc:
        raise RunStorageError(f"run manifest is unreadable: {layout.manifest_path}") from exc
    manifest = load_run_manifest(layout, verify=False)
    workflow_id = manifest.workflow.get("id") if isinstance(manifest.workflow, dict) else None
    if manifest.workflow is not None and workflow_id not in set(accepted_workflows):
        raise RunStorageError(
            f"run {layout.run_id} executed operation {workflow_id}; its Phase {phase_id} "
            "results are that operation's products and cannot stand in for the numbered phase"
        )
    if manifest.dry_run or not manifest.finished_at:
        raise RunStorageError("unfinished or dry runs cannot supply predecessor evidence")
    if manifest.manifest_format_version not in {"3.0.0", "4.0.0"} and manifest.error:
        raise RunStorageError("failed historical runs cannot supply predecessor evidence")
    phase = next((item for item in manifest.phases if item.phase_id == phase_id), None)
    if phase is None or phase.status != "ok" or phase.error:
        raise RunStorageError(f"source Phase {phase_id} did not complete successfully")
    if require_qaqc_passed and not phase.qaqc_passed:
        raise RunStorageError(f"source Phase {phase_id} did not pass deterministic QA/QC")
    if require_advance and phase.gate_status != "go":
        raise RunStorageError(f"source Phase {phase_id} gate did not permit advancement")
    verify_sealed_artifacts(layout, phase.sealed_files, cache=cache)
    if sha256_file(layout.manifest_path) != manifest_sha256:
        raise RunStorageError("source run manifest changed while it was being resolved")
    binding = SourcePhaseBinding(
        phase_id=phase_id,
        source_run_id=layout.run_id,
        source_manifest_sha256=manifest_sha256,
        source_phase_sha256=phase.source_record_sha256,
    )
    return ResolvedSourcePhase(
        binding,
        layout.sealed_phase(phase_id).resolve(),
        tuple(phase.output_artifacts),
        tuple(phase.sealed_files),
        phase.gate_status,
        phase.gate_provisional,
        phase.execution_mode,
        phase.qaqc_pending,
        phase_record=phase.as_dict(),
    )
