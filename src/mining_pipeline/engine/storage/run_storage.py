"""Run-isolated staging, sealing and locking, and the run layout on disk."""

from __future__ import annotations

import json
import os
import re
import stat
import time
import uuid
from collections.abc import Iterable, Mapping
from contextlib import AbstractContextManager, suppress
from dataclasses import dataclass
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
    _validate_phase_id,
    validate_run_id,
)
from mining_pipeline.engine.input_snapshot import InputHashCache, InputSnapshotError
from mining_pipeline.engine.processes import process_running
from mining_pipeline.engine.storage.content_store import ContentStore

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


def generate_run_id(*, now: datetime | None = None, entropy: str | None = None) -> str:
    """Return a UUIDv7 run identity.

    It is built here rather than by ``uuid.uuid7``, which takes no arguments, so that a caller
    can fix its time (``now``) and its random bits (``entropy``). The UUID carries a 48-bit Unix-millisecond timestamp and 74 random bits. This preserves time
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

    @property
    def consumers_dir(self) -> Path:
        """Notes left by the runs that bind this one, one per consumer run."""

        return self.run_dir / "consumers"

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


EXECUTION_LOCK_NAME: Final[str] = ".pipeline.lock"
#: The content-hash cache every run keeps in its runs root. Its presence marks a folder as a runs
#: root, which a delivery's ``provenance`` folder of copied run manifests never is.
INPUT_HASH_CACHE_NAME: Final[str] = ".input-hash-cache.sqlite3"

#: A lock file that names no process is being written by the process that has just created it,
#: unless it is older than this: then that process ended between creating and writing it.
_UNWRITTEN_LOCK_GRACE_SECONDS: Final[float] = 60.0


@dataclass(frozen=True)
class ExecutionLockRecord:
    """A lock file (``ProcessLock``) as found on disk: a runs root's execution lock, or a
    chain's lock, which names no run."""

    path: Path
    content: bytes
    run_id: str | None
    pid: int | None
    acquired_at: datetime | None
    #: Whether the process that took the lock may still hold it. A lock whose process has ended
    #: is stale: nothing removes it, and every later run in the runs root is refused until it is
    #: removed.
    running: bool

    def describe(self) -> str:
        owner = (
            f"run {self.run_id}" if self.run_id else "a run that named itself in no readable way"
        )
        process = f"process {self.pid}" if self.pid is not None else "no recorded process"
        taken = f", taken at {self.acquired_at.isoformat()}" if self.acquired_at else ""
        state = "is still running" if self.running else "is no longer running, so the lock is stale"
        return f"{owner} ({process}{taken}) {state}"


def read_process_lock(path: Path) -> ExecutionLockRecord | None:
    """The lock file at ``path`` and whether its process still runs; None without one."""

    path = Path(path)
    try:
        content = path.read_bytes()
        modified = path.stat().st_mtime
    except FileNotFoundError:
        return None
    run_id: str | None = None
    pid: int | None = None
    acquired: datetime | None = None
    try:
        data = json.loads(content.decode("utf-8"))
    except UnicodeError, ValueError:
        data = None
    if isinstance(data, dict):
        record = cast(dict[str, object], data)
        named, number, taken = record.get("run_id"), record.get("pid"), record.get("acquired_at")
        run_id = named if isinstance(named, str) else None
        pid = number if isinstance(number, int) and not isinstance(number, bool) else None
        if isinstance(taken, str):
            with suppress(ValueError):
                acquired = datetime.fromisoformat(taken)
    if pid is None:
        running = time.time() - modified < _UNWRITTEN_LOCK_GRACE_SECONDS
    else:
        running = process_running(pid, owner_since=acquired)
    return ExecutionLockRecord(path, content, run_id, pid, acquired, running)


def read_execution_lock(runs_root: Path) -> ExecutionLockRecord | None:
    """The runs root's execution lock and whether its process still runs; None without one."""

    return read_process_lock(Path(runs_root) / EXECUTION_LOCK_NAME)


def remove_stale_process_lock(path: Path) -> ExecutionLockRecord | None:
    """Remove the lock file at ``path`` if its process no longer runs; return what was removed.

    A lock whose process still runs is refused. The file is removed only while it holds the bytes
    that were judged stale, so a lock taken again in the meantime is left alone.
    """

    record = read_process_lock(path)
    if record is None:
        return None
    if record.running:
        raise ExecutionLockError(f"the execution lock {record.path} is held: {record.describe()}")
    try:
        current = record.path.read_bytes()
    except FileNotFoundError:
        return None
    if current != record.content:
        raise ExecutionLockError(f"the execution lock {record.path} changed while it was checked")
    record.path.unlink(missing_ok=True)
    return record


def remove_stale_execution_lock(runs_root: Path) -> ExecutionLockRecord | None:
    """Remove the runs root's lock if its process no longer runs (``remove_stale_process_lock``)."""

    return remove_stale_process_lock(Path(runs_root) / EXECUTION_LOCK_NAME)


class ProcessLockHeld(ExecutionLockError):
    """A lock file already exists; ``record`` is what it held, None where it could not be read."""

    def __init__(self, path: Path, record: ExecutionLockRecord | None) -> None:
        super().__init__(f"the lock {path} is taken")
        self.path, self.record = path, record


class ProcessLock(AbstractContextManager["ProcessLock"]):
    """A lock taken by creating its file atomically, which then names the process holding it.

    An existing lock file is never replaced here: ``read_process_lock`` judges whether its process
    still holds it, giving a file that names no process yet a grace period for the process that
    has just created it to write it, and ``remove_stale_process_lock`` removes it only once that
    process has ended.
    """

    def __init__(self, path: Path, fields: Mapping[str, object] | None = None) -> None:
        self.path = Path(path)
        self.fields = dict(fields or {})
        self._owned = False

    def __enter__(self) -> ProcessLock:
        payload = json.dumps(
            {**self.fields, "pid": os.getpid(), "acquired_at": datetime.now(UTC).isoformat()},
            sort_keys=True,
        ).encode("utf-8")
        try:
            descriptor = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError as exc:
            record = None
            with suppress(OSError):
                record = read_process_lock(self.path)
            raise ProcessLockHeld(self.path, record) from exc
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


class ProjectExecutionLock(ProcessLock):
    """Exclusive, fail-closed project execution lock: a stale one is removed only on request."""

    def __init__(self, runs_root: Path, run_id: str) -> None:
        self.runs_root = Path(runs_root).absolute()
        self.run_id = validate_run_id(run_id)
        super().__init__(self.runs_root / EXECUTION_LOCK_NAME, {"run_id": self.run_id})

    def __enter__(self) -> ProjectExecutionLock:
        if has_symlink_component(self.runs_root):
            raise ExecutionLockError(f"runs root must not use a symlink: {self.runs_root}")
        self.runs_root.mkdir(parents=True, exist_ok=True)
        try:
            super().__enter__()
        except ProcessLockHeld as held:
            record = held.record
            if record is not None and not record.running:
                raise ExecutionLockError(
                    f"the project execution lock {self.path} was left behind: "
                    f"{record.describe()}. Remove it with: mining-pipeline runs locks "
                    f'"{self.runs_root}" --remove-stale'
                ) from held
            owner = record.describe() if record is not None else "its owner could not be read"
            raise ExecutionLockError(
                f"another pipeline run owns the project execution lock {self.path}: {owner}"
            ) from held
        return self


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
    store: ContentStore | None = None,
) -> tuple[
    tuple[Path, ...],
    tuple[RunOutputArtifact, ...],
    tuple[RunOutputArtifact, ...],
]:
    """Seal completed declared outputs, then atomically move staging into ``phases/NN``.

    With a ``store``, each staged file is offered to it once its digest is recorded and before
    the phase moves into place, so a file the store shares is checked by the same seal check
    below as every other."""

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
        if is_publishable_relative(relative):
            declared_publishable.add(relative.as_posix())
    discovered_publishable: set[str] = set()
    for candidate in paths.iter_tree_paths(stage):
        access_candidate = paths.accessible_path(candidate)
        if access_candidate.is_symlink():
            raise RunStorageError(f"phase staging contains a symlink: {candidate}")
        if access_candidate.is_file():
            relative = candidate.relative_to(stage)
            if is_publishable_relative(relative):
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
    if store is not None:
        store.seal(stage, sealed_files, run=layout.run_id)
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


@dataclass(frozen=True)
class SealCheck:
    """How a run's sealed phases stand against their seal: complete when every list is empty.

    ``missing`` are sealed files no longer there, ``changed`` those of another size or, where
    ``hashed``, other bytes, ``unsealed`` files in a sealed phase that the seal does not list, and
    ``links`` links (symbolic links, junctions) in a sealed phase, which are never followed.
    """

    sealed: int
    hashed: bool
    missing: tuple[str, ...] = ()
    changed: tuple[str, ...] = ()
    unsealed: tuple[str, ...] = ()
    links: tuple[str, ...] = ()

    @property
    def complete(self) -> bool:
        return not (self.missing or self.changed or self.unsealed or self.links)

    def as_dict(self) -> dict[str, object]:
        return {
            "complete": self.complete,
            "checked_by": "SHA-256" if self.hashed else "presence and size",
            "sealed_files": self.sealed,
            "missing": list(self.missing),
            "changed": list(self.changed),
            "unsealed": list(self.unsealed),
            "links": list(self.links),
        }

    def describe(self) -> str:
        def some(items: tuple[str, ...]) -> str:
            shown = ", ".join(items[:5])
            return shown + (f" and {len(items) - 5} more" if len(items) > 5 else "")

        parts: list[str] = []
        if self.missing:
            parts.append(
                f"sealed run is incomplete: {len(self.missing)} of {self.sealed} sealed files are "
                f"missing ({some(self.missing)})"
            )
        if self.changed:
            parts.append(f"sealed run artifact changed: {some(self.changed)}")
        if self.unsealed:
            parts.append(
                f"sealed phase file inventory changed: {len(self.unsealed)} files the seal does "
                f"not list ({some(self.unsealed)})"
            )
        if self.links:
            parts.append(f"sealed phase contains a symlink or junction: {some(self.links)}")
        return "; ".join(parts) or "the seal holds"


def check_sealed_artifacts(
    layout: RunLayout,
    artifacts: Iterable[RunOutputArtifact],
    *,
    hashes: bool = True,
    cache: InputHashCache | None = None,
) -> SealCheck:
    """Compare a run's sealed phases with their seal without changing anything.

    Every file the seal lists is looked for, and every file in a sealed phase is matched to the
    seal, without following links. ``hashes`` compares each present file's bytes by SHA-256;
    without it only presence and size are compared. A seal that is itself malformed (a path
    named twice or outside the run's phases) is refused.
    """

    expected: dict[str, RunOutputArtifact] = {}
    for artifact in artifacts:
        if artifact.path in expected:
            raise RunStorageError(f"sealed artifact path is duplicated: {artifact.path}")
        parts = Path(artifact.path).parts
        if len(parts) < 3 or parts[0] != "phases":
            raise RunStorageError(f"sealed artifact path is not run-local: {artifact.path}")
        _validate_phase_id(parts[1])
        expected[artifact.path] = artifact
    run_dir = Path(os.path.abspath(layout.run_dir))
    observed: dict[str, int] = {}
    links: list[str] = []
    for phase_id in sorted({Path(path).parts[1] for path in expected}):
        root = run_dir / "phases" / phase_id
        try:
            above = [
                os.lstat(paths.windows_long_path(item, resolve=False))
                for item in (root.parent, root)
            ]
        except FileNotFoundError:
            continue
        if any(paths.is_link(status) for status in above):
            links.append(root.relative_to(run_dir).as_posix())
            continue
        for path, status in paths.tree_entries(root):
            relative = path.relative_to(run_dir).as_posix()
            if paths.is_link(status):
                links.append(relative)
            elif stat.S_ISREG(status.st_mode):
                observed[relative] = status.st_size
    missing: list[str] = []
    changed: list[str] = []
    for relative, artifact in expected.items():
        if relative not in observed:
            missing.append(relative)
            continue
        if observed[relative] != artifact.size_bytes:
            changed.append(relative)
            continue
        if not hashes:
            continue
        try:
            path = require_regular_file_under(
                layout.run_dir, layout.run_dir / Path(relative), description="sealed run artifact"
            )
        except ArtifactSealError as exc:
            raise RunStorageError(str(exc)) from exc
        if _content_sha256(path, cache) != artifact.sha256:
            changed.append(relative)
    return SealCheck(
        sealed=len(expected),
        hashed=hashes,
        missing=tuple(missing),
        changed=tuple(changed),
        unsealed=tuple(sorted(set(observed) - set(expected))),
        links=tuple(sorted(links)),
    )


def verify_sealed_artifacts(
    layout: RunLayout,
    artifacts: Iterable[RunOutputArtifact],
    *,
    cache: InputHashCache | None = None,
) -> None:
    """Fail if any run-sealed artifact is missing, unsafe, or byte-mutated, saying which.

    ``cache`` reuses a content hash only while the file's size, timestamps and identity are
    unchanged, and only where the platform makes those a trustworthy change signal, so repeated
    checks within one execution still detect every rewrite.
    """

    check = check_sealed_artifacts(layout, artifacts, cache=cache)
    if not check.complete:
        raise RunStorageError(f"{layout.run_dir}: {check.describe()}")
