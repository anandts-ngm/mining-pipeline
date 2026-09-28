"""Run-isolated staging, sealing, locking, and compatibility promotion."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import uuid
from collections.abc import Collection, Iterable, Mapping
from contextlib import AbstractContextManager, suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Final, Self, cast

from pydantic import BaseModel, ConfigDict, StringConstraints, field_validator

from mining_pipeline.core.datasets import paths
from mining_pipeline.core.datasets.run_artifacts import (
    ArtifactSealError,
    RunOutputArtifact,
    has_symlink_component,
    is_publishable_relative,
    reconcile_declared_output_artifacts,
    require_regular_file_under,
    seal_output_artifacts,
    sha256_file,
)
from mining_pipeline.core.execution_policy import (
    ExecutionAuthorization,
    ExecutionMode,
    ExecutionPolicyBinding,
    legacy_execution_mode,
    validate_execution_policy_binding,
)
from mining_pipeline.engine.input_snapshot import InputSnapshot

RUN_MANIFEST_FORMAT_VERSION: Final[str] = "3.0.0"
SUPPORTED_RUN_MANIFEST_FORMAT_VERSIONS: Final[frozenset[str]] = frozenset(
    {"2.0.0", "2.1.0", "2.2.0", "2.3.0", "3.0.0"}
)
POLICY_BOUND_RUN_MANIFEST_FORMAT_VERSIONS: Final[frozenset[str]] = frozenset(
    {"2.2.0", "2.3.0", "3.0.0"}
)
RUN_LAYOUT_VERSION: Final[str] = "run-isolated-v1"
CURRENT_VIEW_FILENAME: Final[str] = ".mining_pipeline-current-view.json"
CURRENT_VIEW_FORMAT_VERSION: Final[str] = "2.0.0"
SUPPORTED_CURRENT_VIEW_FORMAT_VERSIONS: Final[frozenset[str]] = frozenset(
    {"1.0.0", CURRENT_VIEW_FORMAT_VERSION}
)
_RUN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_PHASE_SEQUENCE = tuple(f"{value:02d}" for value in range(12)) + ("99",)
Sha256 = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]

_V3_EXECUTION_STATUSES = frozenset({"complete", "failed"})
_V3_EVIDENCE_STATUSES = frozenset({"complete", "data_gap", "invalid"})
_V3_COMPLETE_PHASE_STATUSES = frozenset({"ok", "dry-run", "stub"})
_V3_FAILED_PHASE_STATUSES = frozenset({"qaqc-failed", "error", "not-implemented"})
_INGEST_FAILURE_FIELDS = frozenset({"source", "input_kind", "stage", "layer", "error"})
_PHASE99_COMPATIBILITY_PREFLIGHT_MIN_BYTES = 100 * 1024 * 1024
_PHASE99_COMPATIBILITY_FREE_SPACE_RESERVE_BYTES = 32 * 1024 * 1024 * 1024


class RunStorageError(RuntimeError):
    """Raised when run-local storage cannot be used without ambiguity or mutation."""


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


class SourcePhaseBinding(BaseModel):
    """Stable identity of one sealed predecessor phase consumed by another run."""

    model_config = ConfigDict(extra="forbid", frozen=True, revalidate_instances="always")

    phase_id: str
    source_run_id: str
    source_manifest_sha256: Sha256
    source_phase_sha256: Sha256

    @field_validator("phase_id")
    @classmethod
    def _valid_phase_id(cls, value: str) -> str:
        _validate_phase_id(value)
        return value

    @field_validator("source_run_id")
    @classmethod
    def _valid_source_run_id(cls, value: str) -> str:
        return validate_run_id(value)

    @classmethod
    def model_construct(
        cls,
        _fields_set: set[str] | None = None,
        **values: object,
    ) -> Self:
        del _fields_set, values
        raise TypeError("model_construct is unsupported; use validated construction")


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


def validate_run_id(value: str) -> str:
    stem = value.split(".", 1)[0].upper() if value else ""
    reserved = stem in {"CON", "PRN", "AUX", "NUL"} or (
        re.fullmatch(r"(?:COM|LPT)[1-9]", stem) is not None
    )
    if (
        not value
        or len(value) > 96
        or value in {".", ".."}
        or value.endswith(".")
        or reserved
        or _RUN_ID_RE.fullmatch(value) is None
    ):
        raise RunStorageError("run ID must be one safe portable path component")
    return value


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


def verify_sealed_artifacts(layout: RunLayout, artifacts: Iterable[RunOutputArtifact]) -> None:
    """Fail if any run-sealed artifact is missing, unsafe, or byte-mutated."""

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
            or sha256_file(path) != artifact.sha256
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
) -> ResolvedSourcePhase:
    """Resolve one exact completed source phase from a strict run-manifest contract.

    This is the shared authority boundary for predecessor-run inputs and evidence records. It
    validates the top-level run identity and chronology, every phase identity and inventory, and
    the exact selected phase seal before returning a path. ``require_advance`` additionally
    rejects a phase whose recorded gate did not permit downstream execution.
    """

    _validate_phase_id(phase_id)
    run_id = validate_run_id(source_run_id)
    layout = RunLayout(Path(runs_root).absolute(), run_id)
    try:
        manifest_path = require_regular_file_under(
            layout.run_dir,
            layout.manifest_path,
            description="source run manifest",
        )
        data = json.loads(
            manifest_path.read_text(encoding="utf-8"),
            object_pairs_hook=_unique_json_object,
        )
    except (ArtifactSealError, OSError, UnicodeError, ValueError) as exc:
        raise RunStorageError("source run manifest is invalid") from exc
    if not isinstance(data, dict):
        raise RunStorageError("source run manifest root must be an object")
    manifest_version = data.get("manifest_format_version")
    if manifest_version not in SUPPORTED_RUN_MANIFEST_FORMAT_VERSIONS:
        raise RunStorageError("source run manifest format is unsupported")
    if data.get("run_layout_version") != RUN_LAYOUT_VERSION:
        raise RunStorageError("source run layout is unsupported")
    if data.get("run_id") != run_id or layout.run_dir.name != run_id:
        raise RunStorageError("source run manifest identity does not match its directory")
    execution_identity = data.get("execution_identity")
    if not isinstance(execution_identity, dict) or not all(
        isinstance(key, str) and isinstance(value, str) for key, value in execution_identity.items()
    ):
        raise RunStorageError("source run execution identity is malformed")
    execution_environment = data.get("execution_environment")
    if manifest_version in {"2.3.0", "3.0.0"}:
        if (
            not isinstance(execution_environment, dict)
            or not execution_environment
            or not all(
                isinstance(key, str) and isinstance(value, str)
                for key, value in execution_environment.items()
            )
        ):
            raise RunStorageError("source run execution environment is malformed")
        if execution_identity.get("environment_sha256") != _sha256_json_value(
            execution_environment
        ):
            raise RunStorageError("source run execution-environment identity is inconsistent")
    elif execution_environment is not None:
        raise RunStorageError("legacy source run cannot claim an execution environment")
    started = _aware_datetime(data.get("started_at"), "source run started_at")
    finished = _aware_datetime(data.get("finished_at"), "source run finished_at")
    if finished < started:
        raise RunStorageError("source run timestamps are out of order")
    if data.get("dry_run") is not False:
        raise RunStorageError("dry runs cannot provide sealed predecessor evidence")
    run_error = data.get("error")
    if not isinstance(run_error, str):
        raise RunStorageError("source run error state is malformed")
    if manifest_version != "3.0.0" and run_error != "":
        raise RunStorageError("failed or incomplete runs cannot provide predecessor evidence")

    selected = data.get("selected_phases")
    raw_phases = data.get("phases")
    if (
        not isinstance(selected, list)
        or not selected
        or not all(isinstance(item, str) for item in selected)
        or len(selected) != len(set(selected))
        or not isinstance(raw_phases, list)
        or not raw_phases
    ):
        raise RunStorageError("source run phase selection is malformed")
    for selected_id in selected:
        _validate_phase_id(selected_id)
    if [*selected] != sorted(selected, key=_PHASE_SEQUENCE.index):
        raise RunStorageError("source run phase selection is not in workflow order")
    if manifest_version == "3.0.0":
        raw_snapshots = data.get("input_snapshots")
        if not isinstance(raw_snapshots, list):
            raise RunStorageError("source run input snapshots are malformed")
        try:
            snapshots = tuple(InputSnapshot.model_validate(item) for item in raw_snapshots)
        except ValueError as exc:
            raise RunStorageError("source run input snapshots are malformed") from exc
        if tuple(item.phase_id for item in snapshots) != tuple(selected):
            raise RunStorageError("source run input snapshots do not match phase selection")
        phase_inputs_identity = _sha256_json_value(
            {item.phase_id: item.snapshot_sha256 for item in snapshots}
        )
        if execution_identity.get("phase_inputs_sha256") != phase_inputs_identity:
            raise RunStorageError("source run phase-input identity is inconsistent")

    policy_modes: dict[str, ExecutionMode] = {}
    authorization_map: dict[str, ExecutionAuthorization] = {}
    used_authorization_ids: set[str] = set()
    if manifest_version in POLICY_BOUND_RUN_MANIFEST_FORMAT_VERSIONS:
        try:
            policy_binding = ExecutionPolicyBinding.model_validate(data.get("execution_policy"))
            raw_authorizations = data.get("authorizations")
            if not isinstance(raw_authorizations, list):
                raise ValueError("authorization inventory is not a list")
            authorizations = tuple(
                ExecutionAuthorization.model_validate(item) for item in raw_authorizations
            )
        except ValueError as exc:
            raise RunStorageError("source run execution-policy binding is malformed") from exc
        if tuple(item.phase_id for item in policy_binding.phase_modes) != tuple(selected):
            raise RunStorageError("source run execution-policy phases do not match selection")
        try:
            validate_execution_policy_binding(
                policy_binding,
                cast(list[str], selected),
                dry_run=False,
            )
        except RuntimeError as exc:
            raise RunStorageError("source run execution-policy binding is unauthorized") from exc
        policy_modes = {item.phase_id: item.execution_mode for item in policy_binding.phase_modes}
        authorization_map = {item.authorization_id: item for item in authorizations}
        raw_used = data.get("used_authorization_ids")
        declared_authorization_ids = set(authorization_map)
        allow_unused = manifest_version == "3.0.0" and bool(run_error)
        if (
            len(authorization_map) != len(authorizations)
            or not isinstance(raw_used, list)
            or not all(isinstance(item, str) for item in raw_used)
            or len(set(raw_used)) != len(raw_used)
            or not set(raw_used) <= declared_authorization_ids
            or (not allow_unused and set(raw_used) != declared_authorization_ids)
        ):
            raise RunStorageError("source run authorization inventory is inconsistent")
        used_authorization_ids = set(cast(list[str], raw_used))
    elif any(
        key in data for key in ("execution_policy", "authorizations", "used_authorization_ids")
    ):
        raise RunStorageError("legacy source run cannot claim execution-policy authorization")

    phase_records: dict[str, dict[str, object]] = {}
    for raw_phase in raw_phases:
        if not isinstance(raw_phase, dict):
            raise RunStorageError("source run phase record is malformed")
        raw_phase_id = raw_phase.get("phase_id")
        if not isinstance(raw_phase_id, str):
            raise RunStorageError("source run phase identity is malformed")
        _validate_phase_id(raw_phase_id)
        if raw_phase_id in phase_records or raw_phase_id not in selected:
            raise RunStorageError("source run phase identities are duplicated or unselected")
        if manifest_version == "3.0.0":
            try:
                validate_v3_phase_outcome_record(raw_phase)
            except ValueError as exc:
                raise RunStorageError("source run v3 phase state is inconsistent") from exc
        phase_records[raw_phase_id] = cast(dict[str, object], raw_phase)
    if list(phase_records) != selected[: len(phase_records)]:
        raise RunStorageError("source run phases are not an ordered prefix of its selection")
    if phase_id not in phase_records:
        raise RunStorageError(f"source run does not contain completed Phase {phase_id}")

    phase = phase_records[phase_id]
    if phase.get("status") != "ok" or phase.get("error") != "":
        raise RunStorageError(f"source Phase {phase_id} did not complete successfully")
    recorded_mode = phase.get("execution_mode")
    if manifest_version in POLICY_BOUND_RUN_MANIFEST_FORMAT_VERSIONS:
        try:
            execution_mode = ExecutionMode(recorded_mode)
        except (TypeError, ValueError) as exc:
            raise RunStorageError("source phase execution mode is malformed") from exc
        if execution_mode is not policy_modes[phase_id]:
            raise RunStorageError("source phase execution mode contradicts run policy")
        raw_phase_authorizations = phase.get("authorization_ids")
        if not isinstance(raw_phase_authorizations, list) or not all(
            isinstance(item, str) for item in raw_phase_authorizations
        ):
            raise RunStorageError("source phase authorization inventory is malformed")
        phase_authorization_ids = tuple(cast(list[str], raw_phase_authorizations))
        if (
            tuple(sorted(set(phase_authorization_ids))) != phase_authorization_ids
            or not set(phase_authorization_ids) <= used_authorization_ids
            or any(
                phase_id not in authorization_map[identity].scope_phase_ids
                for identity in phase_authorization_ids
            )
        ):
            raise RunStorageError("source phase authorization inventory is inconsistent")
    else:
        if "execution_mode" in phase or "authorization_ids" in phase:
            raise RunStorageError("legacy source phase cannot claim execution-policy authorization")
        execution_mode = legacy_execution_mode(phase_id)
    if require_qaqc_passed and phase.get("qaqc_passed") is not True:
        raise RunStorageError(f"source Phase {phase_id} did not pass deterministic QA/QC")
    if not isinstance(phase.get("qaqc_pending"), bool):
        raise RunStorageError("source phase QA/QC pending state is malformed")
    pending_count = phase.get("pending_human_review_or_qaqc_count")
    if not isinstance(pending_count, int) or isinstance(pending_count, bool) or pending_count < 0:
        raise RunStorageError("source phase pending count is malformed")
    if phase.get("qaqc_pending") is not (pending_count > 0):
        raise RunStorageError("source phase pending count is inconsistent")

    gate = phase.get("gate")
    if not isinstance(gate, dict):
        raise RunStorageError("source phase gate record is malformed")
    gate_data = cast(dict[str, object], gate)
    gate_status = gate_data.get("status")
    if gate_status not in {"go", "no-go", "blocked"}:
        raise RunStorageError("source phase gate status is malformed")
    if not isinstance(gate_data.get("overridden"), bool) or not isinstance(
        gate_data.get("provisional"), bool
    ):
        raise RunStorageError("source phase gate flags are malformed")
    if require_advance and gate_status != "go":
        raise RunStorageError(f"source Phase {phase_id} gate did not permit advancement")

    outputs_raw = phase.get("output_artifacts")
    sealed_raw = phase.get("sealed_files")
    outputs_list = phase.get("outputs")
    if (
        not isinstance(outputs_raw, list)
        or not isinstance(sealed_raw, list)
        or not isinstance(outputs_list, list)
        or not all(isinstance(item, str) for item in outputs_list)
    ):
        raise RunStorageError("source phase artifact inventory is malformed")
    try:
        outputs = tuple(RunOutputArtifact.model_validate(item) for item in outputs_raw)
        sealed = tuple(RunOutputArtifact.model_validate(item) for item in sealed_raw)
    except ValueError as exc:
        raise RunStorageError("source phase artifact inventory is malformed") from exc
    expected_prefix = ("phases", phase_id)
    try:
        outputs = reconcile_declared_output_artifacts(
            cast(list[str], outputs_list), outputs, sealed
        )
    except (ArtifactSealError, ValueError) as exc:
        raise RunStorageError("source phase artifact inventory is inconsistent") from exc
    if any(tuple(Path(item.path).parts[:2]) != expected_prefix for item in sealed):
        raise RunStorageError("source phase artifact inventory is inconsistent")
    verify_sealed_artifacts(layout, sealed)

    source_phase_sha256 = _sha256_json_value(phase)
    binding = SourcePhaseBinding(
        phase_id=phase_id,
        source_run_id=run_id,
        source_manifest_sha256=sha256_file(manifest_path),
        source_phase_sha256=source_phase_sha256,
    )
    return ResolvedSourcePhase(
        binding=binding,
        phase_dir=layout.sealed_phase(phase_id).resolve(),
        output_artifacts=outputs,
        sealed_files=sealed,
        gate_status=cast(str, gate_status),
        gate_provisional=cast(bool, gate_data["provisional"]),
        execution_mode=execution_mode,
        qaqc_pending=cast(bool, phase["qaqc_pending"]),
    )


def promote_phase_to_current(
    layout: RunLayout,
    phase_id: str,
    output_root: Path,
    artifacts: Iterable[RunOutputArtifact],
    predecessor_bindings: Mapping[str, str] | Iterable[SourcePhaseBinding] = (),
) -> Path:
    """Replace one compatibility phase view and invalidate stale graph descendants.

    ``predecessor_bindings`` accepts either ``phase_id -> source_run_id`` or the immutable
    bindings resolved from source manifests. The default keeps callers that do not yet declare
    lineage compatible while writing the graph-capable current-view format.
    """

    artifact_tuple = tuple(artifacts)
    predecessors = _normalize_predecessor_bindings(phase_id, predecessor_bindings)
    verify_sealed_artifacts(layout, artifact_tuple)
    source = layout.sealed_phase(phase_id)
    if not source.is_dir() or source.is_symlink() or has_symlink_component(source):
        raise RunStorageError(f"sealed phase directory is missing or unsafe: {source}")
    root = Path(output_root).absolute()
    if has_symlink_component(root):
        raise RunStorageError(f"compatibility output root must not use a symlink: {root}")
    root.mkdir(parents=True, exist_ok=True)
    destination = _compatibility_phase_path(root, phase_id)
    current_view, invalidated = _updated_current_view(
        root,
        phase_id,
        layout.run_id,
        artifact_tuple,
        predecessors,
    )
    required_bytes = sum(artifact.size_bytes for artifact in artifact_tuple)
    if phase_id == "99" and required_bytes >= _PHASE99_COMPATIBILITY_PREFLIGHT_MIN_BYTES:
        free_bytes = shutil.disk_usage(root).free
        minimum_free = required_bytes + _PHASE99_COMPATIBILITY_FREE_SPACE_RESERVE_BYTES
        if free_bytes < minimum_free:
            raise RunStorageError(
                "Phase 99 compatibility projection requires "
                f"{required_bytes} bytes plus the "
                f"{_PHASE99_COMPATIBILITY_FREE_SPACE_RESERVE_BYTES}-byte delivery reserve; "
                f"only {free_bytes} bytes are free. The sealed package remains authoritative."
            )
    temporary = root / f".promote-{phase_id}-{uuid.uuid4().hex}"
    backups: dict[str, Path] = {}
    installed = False
    try:
        temporary.mkdir()
        prefix = Path("phases") / phase_id
        expected_copies: set[str] = set()
        for artifact in artifact_tuple:
            relative = Path(artifact.path).relative_to(prefix)
            source_file = require_regular_file_under(
                source,
                source / relative,
                description="sealed compatibility source artifact",
            )
            target = temporary / relative
            paths.make_long_dirs(target.parent)
            _project_artifact(source_file, target)
            copied = require_regular_file_under(
                temporary, target, description="promoted compatibility artifact"
            )
            if (
                paths.accessible_path(copied).stat().st_size != artifact.size_bytes
                or sha256_file(copied) != artifact.sha256
            ):
                raise RunStorageError(f"compatibility promotion changed bytes: {artifact.path}")
            expected_copies.add(relative.as_posix())
        observed_copies = {
            path.relative_to(temporary).as_posix() for path in paths.iter_file_paths(temporary)
        }
        if observed_copies != expected_copies:
            raise RunStorageError("compatibility promotion produced an unexpected file inventory")
        # Re-check after copying so a concurrent mutation of any sealed artifact fails before
        # the compatibility view can be installed. Unlisted transient files are never copied.
        verify_sealed_artifacts(layout, artifact_tuple)

        # Move every affected active view aside before committing metadata. This keeps the
        # previous view recoverable if any directory move or metadata write fails.
        for affected_phase in (phase_id, *invalidated):
            affected = _compatibility_phase_path(root, affected_phase)
            if not affected.exists():
                continue
            _require_safe_compatibility_phase_dir(root, affected_phase)
            backup = root / f".previous-{affected_phase}-{uuid.uuid4().hex}"
            os.replace(affected, backup)
            backups[affected_phase] = backup
        try:
            os.replace(temporary, destination)
            installed = True
        except Exception:
            raise
        try:
            _record_current_view(root, current_view)
        except Exception:
            raise
        for backup in backups.values():
            if backup.exists():
                # Metadata and active directories are already committed. A transient Windows
                # handle must not trigger a destructive rollback after that commit; storage
                # maintenance can report and reclaim the hidden obsolete backup later.
                with suppress(OSError):
                    shutil.rmtree(paths.windows_long_path(backup))
        return destination
    except Exception:
        if installed and destination.exists():
            _require_safe_compatibility_phase_dir(root, phase_id)
            shutil.rmtree(paths.windows_long_path(destination))
        for affected_phase, backup in reversed(tuple(backups.items())):
            affected = _compatibility_phase_path(root, affected_phase)
            if backup.exists() and not affected.exists():
                os.replace(backup, affected)
        raise
    finally:
        if temporary.exists():
            shutil.rmtree(paths.windows_long_path(temporary))


def _project_artifact(source: Path, target: Path) -> None:
    """Copy a sealed artifact into the writable compatibility view.

    A hard link would make the mutable view and immutable run share one inode. Copying is more
    expensive, but it is the only portable guarantee on NTFS that an operator cannot mutate a
    sealed deliverable through ``current``.
    """

    shutil.copy2(paths.windows_long_path(source), paths.windows_long_path(target))


def _normalize_predecessor_bindings(
    phase_id: str,
    bindings: Mapping[str, str] | Iterable[SourcePhaseBinding],
) -> dict[str, str]:
    _validate_phase_id(phase_id)
    if isinstance(bindings, Mapping):
        items: Iterable[tuple[object, object]] = bindings.items()
    else:
        items = ((binding.phase_id, binding.source_run_id) for binding in bindings)
    normalized: dict[str, str] = {}
    try:
        for raw_predecessor, raw_run_id in items:
            if not isinstance(raw_predecessor, str) or not isinstance(raw_run_id, str):
                raise RunStorageError("current-view predecessor binding is malformed")
            _validate_phase_id(raw_predecessor)
            if raw_predecessor == phase_id:
                raise RunStorageError("a current-view phase cannot be its own predecessor")
            run_id = validate_run_id(raw_run_id)
            previous = normalized.setdefault(raw_predecessor, run_id)
            if previous != run_id:
                raise RunStorageError(
                    f"current-view predecessor {raw_predecessor} has conflicting source runs"
                )
    except (AttributeError, TypeError) as exc:
        raise RunStorageError("current-view predecessor binding is malformed") from exc
    return dict(sorted(normalized.items()))


def _updated_current_view(
    output_root: Path,
    phase_id: str,
    run_id: str,
    artifacts: tuple[RunOutputArtifact, ...],
    predecessors: Mapping[str, str],
) -> tuple[dict[str, object], tuple[str, ...]]:
    data = _load_current_view(output_root)
    legacy_phase_ids = set(cast(list[str], data.pop("_legacy_phase_ids", [])))
    phases = cast(dict[str, object], data["phases"])

    invalidated: set[str] = set()
    # Version 1 recorded no lineage. Retaining any other legacy node would permanently upgrade
    # unknown lineage to an incorrect claim of independence, especially when the first new
    # promotion is downstream. Rebuild the mutable projection from this known node onward; sealed
    # run outputs remain untouched and can repopulate other phases explicitly.
    invalidated.update(
        candidate_id for candidate_id in legacy_phase_ids if candidate_id != phase_id
    )
    for candidate_id, raw_node in phases.items():
        node = cast(dict[str, object], raw_node)
        candidate_predecessors = cast(dict[str, str], node["predecessors"])
        if candidate_id != phase_id and candidate_predecessors.get(phase_id) not in {None, run_id}:
            invalidated.add(candidate_id)
    changed = True
    while changed:
        changed = False
        for candidate_id, raw_node in phases.items():
            if candidate_id == phase_id or candidate_id in invalidated:
                continue
            candidate_predecessors = cast(
                dict[str, str], cast(dict[str, object], raw_node)["predecessors"]
            )
            if invalidated.intersection(candidate_predecessors):
                invalidated.add(candidate_id)
                changed = True

    for stale_phase in invalidated:
        del phases[stale_phase]
    phases[phase_id] = {
        "run_id": run_id,
        "artifact_inventory_sha256": _artifact_inventory_sha256(artifacts),
        "predecessors": dict(predecessors),
    }
    _validate_active_current_view_graph(phases)
    return data, tuple(sorted(invalidated, key=_PHASE_SEQUENCE.index))


def _load_current_view(output_root: Path) -> dict[str, object]:
    path = output_root / CURRENT_VIEW_FILENAME
    if not path.exists():
        return {"format_version": CURRENT_VIEW_FORMAT_VERSION, "phases": {}}
    try:
        loaded = json.loads(
            path.read_text(encoding="utf-8"),
            object_pairs_hook=_unique_json_object,
        )
    except (OSError, UnicodeError, ValueError) as exc:
        raise RunStorageError(f"compatibility current-view record is invalid: {path}") from exc
    if not isinstance(loaded, dict):
        raise RunStorageError(f"compatibility current-view record is invalid: {path}")
    version = loaded.get("format_version")
    raw_phases = loaded.get("phases")
    if version not in SUPPORTED_CURRENT_VIEW_FORMAT_VERSIONS or not isinstance(raw_phases, dict):
        raise RunStorageError(f"compatibility current-view record is invalid: {path}")
    phases: dict[str, object] = {}
    for raw_phase_id, raw_node in raw_phases.items():
        if not isinstance(raw_phase_id, str) or not isinstance(raw_node, dict):
            raise RunStorageError(f"compatibility current-view record is invalid: {path}")
        _validate_phase_id(raw_phase_id)
        run_id = raw_node.get("run_id")
        inventory_sha256 = raw_node.get("artifact_inventory_sha256")
        if (
            not isinstance(run_id, str)
            or not isinstance(inventory_sha256, str)
            or _SHA256_RE.fullmatch(inventory_sha256) is None
        ):
            raise RunStorageError(f"compatibility current-view record is invalid: {path}")
        validate_run_id(run_id)
        raw_predecessors = raw_node.get("predecessors", {}) if version == "2.0.0" else {}
        if not isinstance(raw_predecessors, dict):
            raise RunStorageError(f"compatibility current-view record is invalid: {path}")
        predecessors = _normalize_predecessor_bindings(raw_phase_id, raw_predecessors)
        phases[raw_phase_id] = {
            "run_id": run_id,
            "artifact_inventory_sha256": inventory_sha256,
            "predecessors": predecessors,
        }
    _validate_active_current_view_graph(phases)
    result: dict[str, object] = {
        "format_version": CURRENT_VIEW_FORMAT_VERSION,
        "phases": phases,
    }
    if version == "1.0.0":
        result["_legacy_phase_ids"] = list(phases)
    return result


def _validate_active_current_view_graph(phases: Mapping[str, object]) -> None:
    for phase_id, raw_node in phases.items():
        node = cast(dict[str, object], raw_node)
        predecessors = cast(dict[str, str], node["predecessors"])
        for predecessor_id, source_run_id in predecessors.items():
            predecessor = phases.get(predecessor_id)
            if (
                predecessor is not None
                and cast(dict[str, object], predecessor)["run_id"] != source_run_id
            ):
                raise RunStorageError(
                    f"current-view Phase {phase_id} requires Phase {predecessor_id} from "
                    f"run {source_run_id}, but the active predecessor is from another run"
                )


def _compatibility_phase_path(output_root: Path, phase_id: str) -> Path:
    _validate_phase_id(phase_id)
    root = Path(output_root).absolute()
    destination = paths.phase_dir(root, phase_id).absolute()
    if destination.parent != root or destination.name != paths.PHASE_DIRS[phase_id]:
        raise RunStorageError("compatibility phase path is not an exact configured destination")
    return destination


def _require_safe_compatibility_phase_dir(output_root: Path, phase_id: str) -> Path:
    destination = _compatibility_phase_path(output_root, phase_id)
    if not destination.is_dir() or destination.is_symlink() or has_symlink_component(destination):
        raise RunStorageError(f"compatibility phase directory is unsafe: {destination}")
    return destination


def _record_current_view(output_root: Path, data: Mapping[str, object]) -> None:
    path = output_root / CURRENT_VIEW_FILENAME
    temporary = output_root / f"{CURRENT_VIEW_FILENAME}.{uuid.uuid4().hex}.tmp"
    try:
        temporary.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()


def _artifact_inventory_sha256(artifacts: tuple[RunOutputArtifact, ...]) -> str:
    payload = json.dumps(
        [artifact.model_dump(mode="json") for artifact in artifacts],
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _sha256_json_value(value: object) -> str:
    payload = json.dumps(value, separators=(",", ":"), sort_keys=True).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _aware_datetime(value: object, field: str) -> datetime:
    if not isinstance(value, str) or not value:
        raise RunStorageError(f"{field} is missing")
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise RunStorageError(f"{field} is malformed") from exc
    if parsed.utcoffset() is None:
        raise RunStorageError(f"{field} must be timezone-aware")
    return parsed


def _unique_json_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def _validate_phase_id(value: str) -> None:
    if re.fullmatch(r"(0[0-9]|1[01]|99)", value) is None:
        raise RunStorageError(f"invalid phase ID: {value}")
