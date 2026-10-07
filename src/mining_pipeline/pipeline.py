"""Phase registry and the ordered pipeline runner.

Runs phases in order 00 -> 99, honouring the decision gate before advancing,
supporting explicit execution modes and immutable scoped authorizations, and writing a per-run
log plus a top-level run manifest.
"""

from __future__ import annotations

import hashlib
import json
import logging
import shutil
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

from mining_pipeline import __version__
from mining_pipeline.config import InputRecord, ProjectConfig, load_config, load_register
from mining_pipeline.core.datasets import paths, raw_guard, registers, winpath
from mining_pipeline.core.datasets.code_identity import CODE_IDENTITY_ALGORITHM, scoped_code_digest
from mining_pipeline.core.datasets.environment_identity import execution_environment
from mining_pipeline.core.datasets.raw_guard import RawIntegrityError
from mining_pipeline.core.datasets.run_artifacts import (
    ArtifactSealError,
    RunOutputArtifact,
    has_symlink_component,
    reconcile_declared_output_artifacts,
)
from mining_pipeline.core.execution_policy import (
    AuthorizationAction,
    ExecutionAuthorization,
    ExecutionMode,
    ExecutionPolicyBinding,
    ExecutionPolicyError,
    PendingSourceGateRule,
    legacy_execution_mode,
    load_execution_authorizations,
    load_execution_policy,
    phase_gate_subject,
    resolve_execution_policy,
    validate_authorizations_for_run,
)
from mining_pipeline.core.gates import GateDecision, GateStatus
from mining_pipeline.core.methodology import methodology_resource_bytes
from mining_pipeline.core.qaqc import Decision, QAQCReport
from mining_pipeline.engine.input_discovery import phase_input_candidates
from mining_pipeline.engine.input_snapshot import (
    InputHashCache,
    InputSnapshot,
    InputSnapshotError,
    InputStatus,
    build_input_snapshot,
)
from mining_pipeline.engine.phase_registry import (
    PHASE_CLASSES as _PHASE_CLASSES,
)
from mining_pipeline.engine.phase_registry import (
    PHASE_ORDER,
    PHASE_SPECS,
    build_registry,
    phase_spec,
)
from mining_pipeline.engine.storage.evidence_manifest import (
    EvidenceAuthorityResolver,
    EvidenceManifestBinding,
    EvidenceManifestError,
    EvidenceOrigin,
    PhaseEvidenceProduct,
    evidence_bindings,
    register_pipeline_evidence,
)
from mining_pipeline.engine.storage.run_storage import (
    POLICY_BOUND_RUN_MANIFEST_FORMAT_VERSIONS,
    RUN_LAYOUT_VERSION,
    RUN_MANIFEST_FORMAT_VERSION,
    SUPPORTED_RUN_MANIFEST_FORMAT_VERSIONS,
    ProjectExecutionLock,
    ResolvedSourcePhase,
    RunLayout,
    RunStorageError,
    SourcePhaseBinding,
    generate_run_id,
    prepare_staging_phase,
    promote_phase_to_current,
    resolve_source_phase,
    seal_and_finalize_phase,
    validate_execution_roots,
    validate_run_id,
    validate_v3_phase_outcome_record,
    verify_sealed_artifacts,
)
from mining_pipeline.phases.base import Phase, RunContext

# Compatibility aliases; the metadata registry is the sole source of these relationships.
PHASE_CLASSES = _PHASE_CLASSES
PHASE_INPUT_DEPENDENCIES: dict[str, frozenset[str]] = {
    spec.id: spec.required_predecessors for spec in PHASE_SPECS if spec.required_predecessors
}
PHASE_OPTIONAL_INPUT_DEPENDENCIES: dict[str, frozenset[str]] = {
    spec.id: spec.optional_predecessors for spec in PHASE_SPECS if spec.optional_predecessors
}


# --------------------------------------------------------------------------- #
# results & manifest
# --------------------------------------------------------------------------- #


@dataclass
class PhaseOutcome:
    phase_id: str
    name: str
    mode: str
    execution_mode: ExecutionMode
    status: str
    execution_status: str = "pending"
    evidence_status: str = "data_gap"
    advance_allowed: bool = False
    ingest_failures: list[dict[str, str | None]] = field(default_factory=list)
    outputs: list[str] = field(default_factory=list)
    output_artifacts: list[RunOutputArtifact] = field(default_factory=list)
    sealed_files: list[RunOutputArtifact] = field(default_factory=list)
    #: ``qaqc_passed`` means "no QA/QC item failed" — it is True even when items are
    #: still PENDING human completion. ``qaqc_pending`` is the companion signal: a
    #: consumer that needs true completion must read both (passed AND not pending).
    qaqc_passed: bool = False
    qaqc_pending: bool = False
    pending_human_review_or_qaqc_count: int = 0
    gate_status: str = ""
    gate_reason: str = ""
    gate_overridden: bool = False
    gate_provisional: bool = False
    authorization_ids: list[str] = field(default_factory=list)
    error: str = ""

    def as_dict(self) -> dict[str, object]:
        return {
            "phase_id": self.phase_id,
            "name": self.name,
            "mode": self.mode,
            "execution_mode": self.execution_mode.value,
            "status": self.status,
            "execution_status": self.execution_status,
            "evidence_status": self.evidence_status,
            "advance_allowed": self.advance_allowed,
            "ingest_failures": self.ingest_failures,
            "outputs": self.outputs,
            "output_artifacts": [
                artifact.model_dump(mode="json") for artifact in self.output_artifacts
            ],
            "sealed_files": [artifact.model_dump(mode="json") for artifact in self.sealed_files],
            "qaqc_passed": self.qaqc_passed,
            "qaqc_pending": self.qaqc_pending,
            "pending_human_review_or_qaqc_count": self.pending_human_review_or_qaqc_count,
            "gate": {
                "status": self.gate_status,
                "reason": self.gate_reason,
                "overridden": self.gate_overridden,
                "provisional": self.gate_provisional,
            },
            "authorization_ids": self.authorization_ids,
            "error": self.error,
        }


@dataclass
class RunManifest:
    run_id: str
    started_at: str
    dry_run: bool
    override: bool
    selected_phases: list[str]
    phases: list[PhaseOutcome] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    stopped_at: str = ""
    finished_at: str = ""
    #: Set when the run aborts during startup checks (before/at the phase loop) — records the
    #: error so even a failed run leaves a machine-readable manifest.
    error: str = ""
    manifest_format_version: str = RUN_MANIFEST_FORMAT_VERSION
    run_layout_version: str = RUN_LAYOUT_VERSION
    execution_identity: dict[str, str] = field(default_factory=dict)
    execution_environment: dict[str, str] = field(default_factory=dict)
    evidence_manifests: list[EvidenceManifestBinding] = field(default_factory=list)
    source_phases: list[SourcePhaseBinding] = field(default_factory=list)
    input_snapshots: list[InputSnapshot] = field(default_factory=list)
    execution_policy: ExecutionPolicyBinding | None = None
    authorizations: list[ExecutionAuthorization] = field(default_factory=list)
    used_authorization_ids: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, object]:
        value: dict[str, object] = {
            "manifest_format_version": self.manifest_format_version,
            "run_layout_version": self.run_layout_version,
            "run_id": self.run_id,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "dry_run": self.dry_run,
            "override": self.override,
            "selected_phases": self.selected_phases,
            "stopped_at": self.stopped_at,
            "error": self.error,
            "warnings": self.warnings,
            "execution_identity": self.execution_identity,
            "phases": [p.as_dict() for p in self.phases],
        }
        if self.manifest_format_version in {"2.3.0", "3.0.0"}:
            if not self.execution_environment:
                raise ValueError("run manifest v2.3 requires an execution-environment record")
            value["execution_environment"] = self.execution_environment
        if self.manifest_format_version != "2.0.0":
            value["evidence_manifests"] = [
                item.model_dump(mode="json") for item in self.evidence_manifests
            ]
            value["source_phases"] = [item.model_dump(mode="json") for item in self.source_phases]
        if self.manifest_format_version in POLICY_BOUND_RUN_MANIFEST_FORMAT_VERSIONS:
            if self.execution_policy is None:
                raise ValueError("policy-bound run manifest requires an execution-policy binding")
            value["execution_policy"] = self.execution_policy.model_dump(mode="json")
            value["authorizations"] = [item.model_dump(mode="json") for item in self.authorizations]
            value["used_authorization_ids"] = self.used_authorization_ids
        if self.manifest_format_version == "3.0.0":
            snapshot_phases_match = tuple(item.phase_id for item in self.input_snapshots) == tuple(
                self.selected_phases
            )
            startup_failed = bool(self.error) and not self.phases
            if not snapshot_phases_match and not startup_failed:
                raise ValueError("run manifest v3 requires one ordered input snapshot per phase")
            value["input_snapshots"] = [
                item.model_dump(mode="json") for item in self.input_snapshots
            ]
        return value


# --------------------------------------------------------------------------- #
# selection & validation
# --------------------------------------------------------------------------- #


def select_phases(
    registry: list[Phase],
    *,
    from_: str | None = None,
    to: str | None = None,
    only: list[str] | None = None,
) -> list[Phase]:
    """Filter the registry by --only or the --from/--to range (inclusive)."""
    selected_ids = set(select_phase_ids(from_=from_, to=to, only=only))
    return [phase for phase in registry if phase.id in selected_ids]


def select_phase_ids(
    *,
    from_: str | None = None,
    to: str | None = None,
    only: list[str] | None = None,
) -> list[str]:
    """Validate a phase selection using metadata, before importing implementations."""

    if only is not None:
        # `only is not None` (not `if only`): an explicitly-empty list — e.g. `--only ,` which the
        # CLI reduces to [] — must error, not fall through to the full-range branch (which would
        # silently run every phase). Reject empty/whitespace tokens too ('' .zfill(2) == '00').
        cleaned = [p.strip() for p in only if p.strip()]
        if not cleaned:
            raise SelectionError("--only was given but contained no phase ids")
        wanted = {p.zfill(2) for p in cleaned}
        unknown = wanted - set(PHASE_ORDER)
        if unknown:
            raise SelectionError(f"Unknown phase id(s): {sorted(unknown)}")
        return [phase_id for phase_id in PHASE_ORDER if phase_id in wanted]

    if from_ and from_.zfill(2) not in PHASE_ORDER:
        raise SelectionError(f"Unknown phase id: --from {from_}")
    if to and to.zfill(2) not in PHASE_ORDER:
        raise SelectionError(f"Unknown phase id: --to {to}")
    start = PHASE_ORDER.index(from_.zfill(2)) if from_ else 0
    end = PHASE_ORDER.index(to.zfill(2)) if to else len(PHASE_ORDER) - 1
    if start > end:
        raise SelectionError(f"--from {from_} comes after --to {to}")
    return list(PHASE_ORDER[start : end + 1])


def validate_raw_inputs(register: list[InputRecord], raw_root: Path) -> list[str]:
    """Return the registered filenames that are absent from ``raw_root``."""
    present = set(raw_guard.registered_input_index(raw_root, register))
    return [r.filename for r in register if r.filename not in present]


class MissingRawDataError(RuntimeError):
    """Raised on a real run when registered raw inputs are not present."""


class PathTooLongError(RuntimeError):
    """Raised on a real run when generated paths would exceed the Windows limit."""


class SelectionError(ValueError):
    """Raised when --only/--from/--to name an unknown or empty phase id.

    Subclasses ValueError so existing ``pytest.raises(ValueError)`` callers still match.
    """


class ResumeError(RunStorageError):
    """Raised when an existing run cannot be resumed without changing its identity."""


def _acknowledged_absent(config: ProjectConfig) -> set[str]:
    """Filenames the raw manifest records as documented gaps (absent from the archive)."""
    mpath = config.manifest_path
    if not (mpath and mpath.exists()):
        return set()
    from mining_pipeline.core.datasets.ingest import acknowledged_absent, load_manifest

    return acknowledged_absent(load_manifest(mpath))


def _manifest_present_names(config: ProjectConfig) -> set[str]:
    """Filenames the manifest records as PRESENT in the canonical archive (status 'matched')."""
    mpath = config.manifest_path
    if not (mpath and mpath.exists()):
        return set()
    from mining_pipeline.core.datasets.ingest import load_manifest

    return {fn for fn, e in load_manifest(mpath).items() if e.present_in_archive}


def _missing_raw_message(
    unexpected: list[str],
    register: list[InputRecord],
    present_names: set[str],
    config: ProjectConfig,
) -> str:
    """Build the missing-raw-data error, flagging a likely *incomplete directory walk*.

    A common trap is pointing ``raw_root`` at a cloud virtual filesystem (e.g. Google Drive for
    Desktop): its directory listing under-enumerates for Python's walk, so files the manifest
    records as present read as 'missing'. When the walk found *some* inputs yet is missing ones the
    manifest says are present, we say so explicitly — so the operator syncs a real local copy
    instead of chasing phantom gaps. Cross-checks the walk count against the manifest.
    """
    expected_present = _manifest_present_names(config)
    walked_present = sum(1 for r in register if r.filename in present_names)
    suspect = [m for m in unexpected if m in expected_present]
    lines = [
        f"{len(unexpected)} registered raw input(s) missing from {config.raw_root}.",
        "First few: " + ", ".join(unexpected[:10]),
    ]
    if expected_present:
        lines.append(
            f"(directory walk found {walked_present}/{len(expected_present)} manifest-listed inputs.)"
        )
    if suspect and present_names:
        lines.append(
            f"{len(suspect)} of the missing file(s) are recorded PRESENT in the manifest. If "
            "raw_root is a cloud virtual filesystem (e.g. Google Drive for Desktop), its directory "
            "listing can be incomplete for Python — copy the archive to a real LOCAL folder and "
            "point raw_root there. Otherwise these were removed or not yet synced."
        )
    lines.append("Point paths.raw_root at a complete local archive, or use --dry-run.")
    return "\n".join(lines)


def baseline_checksum_path(config: ProjectConfig) -> Path:
    """Location of the SHA-256 baseline written by Phase 00."""
    return paths.phase_dir(config.output_root, "00") / "SHA-256_Checksum_Register.csv"


def verify_raw_integrity(
    config: ProjectConfig,
    *,
    baseline: ResolvedSourcePhase | None,
    authorizations: tuple[ExecutionAuthorization, ...],
    selected_phases: list[str],
    used_authorization_ids: set[str],
    logger: logging.Logger,
) -> raw_guard.IntegrityResult | None:
    """Verify raw_root against an immutable sealed Phase 00 baseline, if one exists.

    Enforces the read-only invariant across runs: if a raw file changed or vanished
    since it was archived, a real run stops loudly unless exact raw-identity transition records
    cover every selected phase. Returns the result, or ``None`` when there is no baseline yet.
    """
    if baseline is None:
        return None
    checksum_path = baseline.phase_dir / "SHA-256_Checksum_Register.csv"
    expected = registers.read_checksum_register_csv(checksum_path)
    if not expected:
        raise RawIntegrityError(
            f"sealed Phase 00 baseline {baseline.binding.source_run_id} lacks checksums"
        )
    result = raw_guard.verify_against(config.raw_root, expected)
    if result.ok:
        logger.info(
            "Raw integrity OK vs sealed Phase 00 run %s (%d files).",
            baseline.binding.source_run_id,
            len(expected),
        )
        return result
    msg = (
        f"Raw integrity check failed vs baseline: {result.summary()}. "
        f"changed={result.mismatched[:5]} missing={result.missing[:5]}. "
        "Create an exact data-custodian RawIdentityTransition before changing the baseline."
    )
    current = {
        item.relative_path: item.sha256
        for item in raw_guard.build_checksum_records(config.raw_root)
    }
    old_identity = _sha256_json(expected)
    new_identity = _sha256_json(current)
    matching = tuple(
        item
        for item in authorizations
        if item.action is AuthorizationAction.RAW_IDENTITY_TRANSITION
        and item.subject == "raw-archive"
        and item.old_identity_sha256 == old_identity
        and item.new_identity_sha256 == new_identity
    )
    covered = {phase for item in matching for phase in item.scope_phase_ids}
    if set(selected_phases) <= covered:
        used_authorization_ids.update(item.authorization_id for item in matching)
        logger.warning(
            "Scoped raw identity transition accepted for %s; old=%s new=%s. %s",
            selected_phases,
            old_identity,
            new_identity,
            msg,
        )
        return result
    logger.error(msg)
    raise RawIntegrityError(msg)


def _latest_phase00_baseline(
    runs_root: Path,
    *,
    exclude_run_id: str,
) -> ResolvedSourcePhase | None:
    """Return the latest strictly valid sealed Phase 00 run."""

    root = Path(runs_root)
    if not root.is_dir():
        return None
    candidates: list[tuple[datetime, str]] = []
    for directory in sorted(root.iterdir(), key=lambda path: path.name):
        if not directory.is_dir() or directory.name == exclude_run_id:
            continue
        try:
            manifest_path = directory / "run_manifest.json"
            data = json.loads(manifest_path.read_text(encoding="utf-8"))
            phases = data.get("phases")
            if not isinstance(phases, list) or not any(
                isinstance(item, dict)
                and item.get("phase_id") == "00"
                and item.get("status") == "ok"
                for item in phases
            ):
                continue
            finished = datetime.fromisoformat(str(data["finished_at"]))
            if finished.tzinfo is None:
                continue
        except (KeyError, OSError, TypeError, ValueError):
            continue
        candidates.append((finished, directory.name))
    for _finished, candidate_run_id in sorted(candidates, reverse=True):
        try:
            return resolve_source_phase(
                root,
                "00",
                candidate_run_id,
                require_advance=True,
                require_qaqc_passed=True,
            )
        except RunStorageError:
            continue
    return None


def _resume_phase00_baseline_id(manifest_path: Path) -> str | None:
    try:
        data = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
        bindings = data.get("source_phases", [])
        if not isinstance(bindings, list):
            raise ValueError
        phase00 = [
            item for item in bindings if isinstance(item, dict) and item.get("phase_id") == "00"
        ]
        if len(phase00) > 1:
            raise ValueError
        return str(phase00[0]["source_run_id"]) if phase00 else None
    except (KeyError, OSError, TypeError, ValueError) as exc:
        raise ResumeError("resume Phase 00 baseline binding is malformed") from exc


def candidate_output_paths(
    config: ProjectConfig,
    register: list[InputRecord],
    *,
    selected_phases: Collection[str] | None = None,
    execution_root: Path | None = None,
) -> list[Path]:
    """Representative paths the pipeline will create (for the length pre-flight).

    Dominated by the 79 working copies (which hold the longest filenames) plus the
    known Phase 01 GIS deliverables.
    """
    selected = set(PHASE_ORDER if selected_phases is None else selected_phases)
    out: list[Path] = []
    archive = (
        execution_root / "00"
        if execution_root is not None
        else paths.phase_dir(config.output_root, "00")
    )
    if "00" in selected:
        for r in register:
            out.append(archive / r.evidence_group / r.filename)
    p1 = (
        execution_root / "01"
        if execution_root is not None
        else paths.phase_dir(config.output_root, "01")
    )
    if "01" in selected:
        prefix = config.register_prefix
        out.append(p1 / "06_Master_GeoPackage_Schema" / f"{prefix}_Master_GIS_Database.gpkg")
        out.append(p1 / "03_CRS_Check" / f"{prefix}_CRS_Georeference_QAQC_Log.xlsx")
    return out


def preflight_path_lengths(
    config: ProjectConfig,
    register: list[InputRecord],
    *,
    dry_run: bool,
    logger: logging.Logger,
    selected_phases: Collection[str] | None = None,
    limit: int = winpath.WINDOWS_MAX_PATH,
    enabled: bool | None = None,
    execution_root: Path | None = None,
) -> list[str]:
    """Fail before phase writes when generated paths exceed ``limit``.

    Skipped entirely when long-path support is enabled (or undeterminable -> we do
    not block). A dry run still writes scaffolding, so it must fail at the same
    preflight boundary as a real run. ``enabled`` may be supplied for testing.
    """
    if enabled is None:
        enabled = winpath.long_paths_enabled()
    if enabled is not False:  # True or None -> do not block
        return []
    hits = winpath.overlength_paths(
        candidate_output_paths(
            config,
            register,
            selected_phases=selected_phases,
            execution_root=execution_root,
        ),
        limit=limit,
    )
    if not hits:
        return []
    longest, length = hits[0]
    warning = (
        f"{len(hits)} output path(s) would exceed {limit} chars (longest {length}: {longest}). "
        "Enable Windows long paths (LongPathsEnabled=1) or shorten paths.runs_root."
    )
    mode = "dry-run" if dry_run else "real-run"
    warning = f"{warning} Refusing {mode} before creating phase artifacts."
    logger.error(warning)
    raise PathTooLongError(warning)


# --------------------------------------------------------------------------- #
# immutable execution identity and resume
# --------------------------------------------------------------------------- #


def _sha256_json(value: object) -> str:
    payload = json.dumps(value, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _project_configuration_identity(config: ProjectConfig, selected_phases: list[str]) -> str:
    data = config.model_dump(mode="json", context={"config_serialization_version": "v2"})
    data.pop("base_dir", None)
    if "05" not in selected_phases:
        data.pop("phase05_survey", None)
    configured_paths = data.get("paths")
    if isinstance(configured_paths, dict):
        for phase_id in ("05", "06", "07", "08"):
            if phase_id not in selected_phases:
                for key in tuple(configured_paths):
                    if key.startswith(f"phase{phase_id}"):
                        configured_paths.pop(key)
    return _sha256_json(data)


def _methodology_contract_identity(selected_phases: list[str]) -> str:
    """Hash the packaged methodology bytes the selected runtime can load."""

    names = {"execution_policy.json"}
    if "02" in selected_phases:
        names.add("phase02_processing.json")
    if "04" in selected_phases:
        names.add("phase04_migration.json")
    records: list[dict[str, object]] = []
    for name in sorted(names):
        payload = methodology_resource_bytes(name)
        records.append(
            {
                "resource": name,
                "sha256": hashlib.sha256(payload).hexdigest(),
                "size_bytes": len(payload),
            }
        )
    return _sha256_json(records)


def _code_identity(selected_phases: list[str]) -> str:
    seeds = {
        "mining_pipeline.pipeline",
        "mining_pipeline.phases.base",
        *(phase_spec(phase_id).module for phase_id in selected_phases),
    }
    digest = scoped_code_digest(seeds)
    return f"{__version__}:{CODE_IDENTITY_ALGORITHM}:{digest}"


def _source_inventory_identity(snapshots: tuple[InputSnapshot, ...]) -> str:
    raw_entries = [
        entry.model_dump(mode="json")
        for snapshot in snapshots
        for entry in snapshot.entries
        if any(key.startswith("raw:") for key in entry.source_keys)
    ]
    return _sha256_json(raw_entries)


def _execution_identity(
    config: ProjectConfig,
    register: list[InputRecord],
    *,
    environment: Mapping[str, str],
    selected_phases: list[str],
    dry_run: bool,
    execution_policy: ExecutionPolicyBinding,
    authorizations: tuple[ExecutionAuthorization, ...],
    selected_evidence: tuple[EvidenceManifestBinding, ...] = (),
    source_phases: tuple[SourcePhaseBinding, ...] = (),
    input_snapshots: tuple[InputSnapshot, ...] = (),
) -> dict[str, str]:
    parameters = {
        "selected_phases": selected_phases,
        "dry_run": dry_run,
        "execution_policy": execution_policy.model_dump(mode="json"),
        "authorizations": [item.model_dump(mode="json") for item in authorizations],
    }
    if selected_evidence:
        parameters["evidence_manifests"] = [
            item.model_dump(mode="json") for item in selected_evidence
        ]
    if source_phases:
        parameters["source_phases"] = [item.model_dump(mode="json") for item in source_phases]
    register_data = [item.model_dump(mode="json") for item in register]
    identity = {
        "source_inventory_sha256": _source_inventory_identity(input_snapshots),
        "input_register_sha256": _sha256_json(register_data),
        "project_configuration_sha256": _project_configuration_identity(config, selected_phases),
        "methodology_contract_sha256": _methodology_contract_identity(selected_phases),
        "code_version": _code_identity(selected_phases),
        "environment_sha256": _sha256_json(environment),
        "parameters_sha256": _sha256_json(parameters),
        "execution_policy_sha256": execution_policy.policy_sha256,
        "phase_inputs_sha256": _sha256_json(
            {item.phase_id: item.snapshot_sha256 for item in input_snapshots}
        ),
    }
    if authorizations:
        identity["authorizations_sha256"] = _sha256_json(
            [item.model_dump(mode="json") for item in authorizations]
        )
    if selected_evidence:
        identity["evidence_manifests_sha256"] = _sha256_json(
            [item.model_dump(mode="json") for item in selected_evidence]
        )
    if source_phases:
        identity["source_phases_sha256"] = _sha256_json(
            [item.model_dump(mode="json") for item in source_phases]
        )
    return identity


def _build_phase_input_snapshots(
    config: ProjectConfig,
    register: list[InputRecord],
    selected: list[Phase],
    *,
    dry_run: bool,
) -> tuple[InputSnapshot, ...]:
    raw_records = _selected_raw_records(config, register, selected) if not dry_run else []
    raw_index = (
        raw_guard.registered_input_index(config.raw_root, raw_records) if raw_records else {}
    )
    snapshots: list[InputSnapshot] = []
    cache_path = config.runs_root / ".input-hash-cache.sqlite3"
    with InputHashCache(cache_path) as cache:
        for phase in selected:
            candidates = phase_input_candidates(
                config,
                register,
                phase,
                raw_index=raw_index,
                dry_run=dry_run,
            )
            snapshots.append(build_input_snapshot(phase.id, candidates, cache=cache))
    return tuple(snapshots)


def _selected_raw_names(
    config: ProjectConfig, register: list[InputRecord], selected: list[Phase]
) -> set[str]:
    return {item.filename for item in _selected_raw_records(config, register, selected)}


def _selected_raw_records(
    config: ProjectConfig, register: list[InputRecord], selected: list[Phase]
) -> list[InputRecord]:
    selected_nos: set[int] = set()
    for phase in selected:
        if not phase.consumes_raw_archive:
            continue
        if phase.input_numbers and config.input_register.phase_binding == "pinned":
            wanted = set(phase.input_numbers)
            selected_nos.update(item.no for item in register if item.no in wanted)
        else:
            selected_nos.update(item.no for item in register if item.primary_phase == phase.id)
    return [item for item in register if item.no in selected_nos]


def _failed_snapshot_entries(snapshots: tuple[InputSnapshot, ...]) -> list[str]:
    return [
        f"Phase {snapshot.phase_id} {','.join(entry.source_keys)}: {entry.reason}"
        for snapshot in snapshots
        for entry in snapshot.entries
        if entry.status is InputStatus.FAILED
    ]


def _phase_predecessor_bindings(
    phase_id: str,
    layout: RunLayout,
    external_bindings: tuple[SourcePhaseBinding, ...],
) -> dict[str, str]:
    spec = phase_spec(phase_id)
    declared = spec.required_predecessors | spec.optional_predecessors
    external = {item.phase_id: item.source_run_id for item in external_bindings}
    resolved: dict[str, str] = {}
    for predecessor in sorted(declared):
        if layout.sealed_phase(predecessor).is_dir():
            resolved[predecessor] = layout.run_id
        elif predecessor in external:
            resolved[predecessor] = external[predecessor]
    return resolved


def _identity_for_manifest_version(
    identity: Mapping[str, str], format_version: str
) -> dict[str, str]:
    value = dict(identity)
    if format_version not in {"2.3.0", "3.0.0"}:
        value.pop("environment_sha256", None)
    if format_version != "3.0.0":
        value.pop("phase_inputs_sha256", None)
    return value


def _pending_source_mode(
    rules: tuple[PendingSourceGateRule, ...],
    *,
    source_phase_id: str,
    consumer_phase_id: str,
    execution_modes: Mapping[str, ExecutionMode],
) -> ExecutionMode | None:
    source_mode = execution_modes.get(source_phase_id)
    consumer_mode = execution_modes.get(consumer_phase_id)
    matching = tuple(
        rule
        for rule in rules
        if rule.source_phase_id == source_phase_id
        and (source_mode is None or rule.source_mode is source_mode)
        and rule.consumer_phase_id == consumer_phase_id
        and rule.consumer_mode is consumer_mode
    )
    if len(matching) > 1:
        raise ExecutionPolicyError("execution policy ambiguously permits a pending source gate")
    return matching[0].source_mode if matching else None


def _required_external_phases(
    selected_ids: list[str],
    *,
    dry_run: bool,
    execution_modes: Mapping[str, ExecutionMode],
    pending_gate_rules: tuple[PendingSourceGateRule, ...],
    dependencies: Mapping[str, frozenset[str]] = PHASE_INPUT_DEPENDENCIES,
) -> dict[str, ExecutionMode | None]:
    if dry_run:
        return {}
    available: set[str] = set()
    required: dict[str, ExecutionMode | None] = {}
    for phase_id in selected_ids:
        for dependency in dependencies.get(phase_id, frozenset()):
            if dependency not in available:
                pending_mode = _pending_source_mode(
                    pending_gate_rules,
                    source_phase_id=dependency,
                    consumer_phase_id=phase_id,
                    execution_modes=execution_modes,
                )
                if dependency not in required:
                    required[dependency] = pending_mode
                elif required[dependency] != pending_mode:
                    # A strict consumer always wins when the same external source feeds more than
                    # one selected phase. A provisional bridge must never weaken another phase.
                    required[dependency] = None
        available.add(phase_id)
    return required


def _resolve_source_phases(
    runs_root: Path,
    required: Mapping[str, ExecutionMode | None],
    selectors: Mapping[str, str],
    *,
    optional: Mapping[str, ExecutionMode | None] | None = None,
) -> tuple[ResolvedSourcePhase, ...]:
    permitted = set(required) | set(optional or {})
    missing = sorted(set(required) - set(selectors))
    extra = sorted(set(selectors) - permitted)
    if missing or extra:
        raise RunStorageError(
            "predecessor-run selectors must cover every external phase dependency "
            f"(missing={missing}, unexpected={extra})"
        )
    # An optional predecessor that was not selected simply does not resolve; the consuming phase
    # records its absence rather than the run failing.
    required = {**{k: v for k, v in (optional or {}).items() if k in selectors}, **required}
    resolved: list[ResolvedSourcePhase] = []
    for phase_id, source_run_id in sorted(selectors.items()):
        pending_mode = required[phase_id]
        source = resolve_source_phase(
            runs_root,
            phase_id,
            source_run_id,
            require_advance=pending_mode is None,
            require_qaqc_passed=True,
        )
        if pending_mode is not None:
            if source.execution_mode is not pending_mode:
                raise RunStorageError(
                    f"source Phase {phase_id} is not a {pending_mode.value} execution"
                )
            if source.gate_status != GateStatus.GO.value and not (
                source.gate_status == GateStatus.BLOCKED.value and source.qaqc_pending
            ):
                raise RunStorageError(
                    f"source Phase {phase_id} is not a passing run with pending human items"
                )
        resolved.append(source)
    return tuple(resolved)


def _can_feed_pending_gate_consumer(
    *,
    source_phase_id: str,
    consumer_phase_id: str | None,
    decision: GateDecision,
    qaqc_passed: bool,
    qaqc_pending: bool,
    execution_modes: Mapping[str, ExecutionMode],
    rules: tuple[PendingSourceGateRule, ...],
) -> bool:
    if (
        consumer_phase_id is None
        or decision.status is not GateStatus.BLOCKED
        or not qaqc_passed
        or not qaqc_pending
    ):
        return False
    return (
        _pending_source_mode(
            rules,
            source_phase_id=source_phase_id,
            consumer_phase_id=consumer_phase_id,
            execution_modes=execution_modes,
        )
        is execution_modes[source_phase_id]
    )


def _phase_outcome_from_dict(
    value: dict[str, Any], *, format_version: str, dry_run: bool
) -> PhaseOutcome:
    if format_version == "3.0.0":
        try:
            validate_v3_phase_outcome_record(value)
        except ValueError as exc:
            raise ResumeError("run manifest v3 phase state is inconsistent") from exc
    gate = value.get("gate")
    if not isinstance(gate, dict):
        raise ResumeError("run manifest phase gate is malformed")
    artifacts = value.get("output_artifacts")
    sealed_files = value.get("sealed_files")
    if not isinstance(artifacts, list) or not isinstance(sealed_files, list):
        raise ResumeError("run manifest phase artifact inventory is malformed")
    outputs = value.get("outputs")
    if not isinstance(outputs, list) or not all(isinstance(item, str) for item in outputs):
        raise ResumeError("run manifest phase output inventory is malformed")
    raw_authorizations = value.get("authorization_ids", [])
    if not isinstance(raw_authorizations, list) or not all(
        isinstance(item, str) for item in raw_authorizations
    ):
        raise ResumeError("run manifest phase authorization inventory is malformed")
    raw_ingest_failures = value.get("ingest_failures", [])
    if not isinstance(raw_ingest_failures, list) or not all(
        isinstance(item, dict)
        and all(isinstance(key, str) for key in item)
        and all(field is None or isinstance(field, str) for field in item.values())
        for item in raw_ingest_failures
    ):
        raise ResumeError("run manifest phase input-failure inventory is malformed")
    if format_version not in POLICY_BOUND_RUN_MANIFEST_FORMAT_VERSIONS and (
        raw_authorizations or "execution_mode" in value or "authorization_ids" in value
    ):
        raise ResumeError("legacy run phase cannot claim execution-policy authorization")
    if format_version in POLICY_BOUND_RUN_MANIFEST_FORMAT_VERSIONS and tuple(
        sorted(set(cast(list[str], raw_authorizations)))
    ) != tuple(raw_authorizations):
        raise ResumeError("run manifest phase authorization inventory is inconsistent")
    try:
        phase_id = str(value["phase_id"])
        execution_mode = (
            ExecutionMode(value["execution_mode"])
            if format_version in POLICY_BOUND_RUN_MANIFEST_FORMAT_VERSIONS
            else legacy_execution_mode(phase_id, dry_run=dry_run)
        )
        return PhaseOutcome(
            phase_id=phase_id,
            name=str(value["name"]),
            mode=str(value["mode"]),
            execution_mode=execution_mode,
            status=str(value["status"]),
            execution_status=str(value.get("execution_status", "complete")),
            evidence_status=str(
                value.get(
                    "evidence_status",
                    "data_gap" if value.get("qaqc_pending") is True else "complete",
                )
            ),
            advance_allowed=value.get("advance_allowed", gate.get("status") == "go") is True,
            ingest_failures=cast(list[dict[str, str | None]], raw_ingest_failures),
            outputs=cast(list[str], outputs),
            output_artifacts=[RunOutputArtifact.model_validate(item) for item in artifacts],
            sealed_files=[RunOutputArtifact.model_validate(item) for item in sealed_files],
            qaqc_passed=value.get("qaqc_passed") is True,
            qaqc_pending=value.get("qaqc_pending") is True,
            pending_human_review_or_qaqc_count=int(
                value.get("pending_human_review_or_qaqc_count", 0)
            ),
            gate_status=str(gate.get("status", "")),
            gate_reason=str(gate.get("reason", "")),
            gate_overridden=gate.get("overridden") is True,
            gate_provisional=gate.get("provisional") is True,
            authorization_ids=cast(list[str], raw_authorizations),
            error=str(value.get("error", "")),
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise ResumeError("run manifest phase record is malformed") from exc


def _load_resume_manifest(layout: RunLayout) -> RunManifest:
    try:
        data = json.loads(layout.manifest_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError) as exc:
        raise ResumeError(f"run manifest is unreadable: {layout.manifest_path}") from exc
    if not isinstance(data, dict):
        raise ResumeError("run manifest root must be an object")
    format_version = data.get("manifest_format_version")
    if format_version not in SUPPORTED_RUN_MANIFEST_FORMAT_VERSIONS:
        raise ResumeError("run manifest format is unsupported for resume")
    if data.get("run_layout_version") != RUN_LAYOUT_VERSION:
        raise ResumeError("run manifest layout is unsupported for resume")
    if data.get("run_id") != layout.run_id:
        raise ResumeError("run manifest identity does not match its directory")
    phases = data.get("phases")
    identity = data.get("execution_identity")
    selected = data.get("selected_phases")
    raw_evidence = data.get("evidence_manifests", [])
    raw_source_phases = data.get("source_phases", [])
    raw_policy = data.get("execution_policy")
    raw_authorizations = data.get("authorizations", [])
    raw_used_authorizations = data.get("used_authorization_ids", [])
    raw_environment = data.get("execution_environment", {})
    raw_input_snapshots = data.get("input_snapshots", [])
    if (
        not isinstance(phases, list)
        or not all(isinstance(value, dict) for value in phases)
        or not isinstance(identity, dict)
        or not all(
            isinstance(key, str) and isinstance(value, str) for key, value in identity.items()
        )
        or not isinstance(selected, list)
        or not all(isinstance(value, str) for value in selected)
        or not isinstance(raw_evidence, list)
        or not isinstance(raw_source_phases, list)
        or not isinstance(raw_authorizations, list)
        or not isinstance(raw_used_authorizations, list)
        or not all(isinstance(value, str) for value in raw_used_authorizations)
        or not isinstance(raw_environment, dict)
        or not isinstance(raw_input_snapshots, list)
        or not all(
            isinstance(key, str) and isinstance(value, str)
            for key, value in raw_environment.items()
        )
    ):
        raise ResumeError("run manifest execution identity is malformed")
    if format_version in {"2.3.0", "3.0.0"} and not raw_environment:
        raise ResumeError("run manifest execution environment is missing")
    if format_version not in {"2.3.0", "3.0.0"} and raw_environment:
        raise ResumeError("legacy run manifest cannot claim an execution environment")
    try:
        manifest_evidence = [EvidenceManifestBinding.model_validate(item) for item in raw_evidence]
        source_phases = [SourcePhaseBinding.model_validate(item) for item in raw_source_phases]
        execution_policy = (
            ExecutionPolicyBinding.model_validate(raw_policy)
            if format_version in POLICY_BOUND_RUN_MANIFEST_FORMAT_VERSIONS
            else None
        )
        authorizations = (
            [ExecutionAuthorization.model_validate(item) for item in raw_authorizations]
            if format_version in POLICY_BOUND_RUN_MANIFEST_FORMAT_VERSIONS
            else []
        )
        input_snapshots = [InputSnapshot.model_validate(item) for item in raw_input_snapshots]
    except ValueError as exc:
        raise ResumeError("run manifest source or evidence binding is malformed") from exc
    source_ids = [item.phase_id for item in source_phases]
    if source_ids != sorted(set(source_ids)):
        raise ResumeError("run manifest predecessor phase bindings are duplicated or unordered")
    if format_version == "2.0.0" and (manifest_evidence or source_phases):
        raise ResumeError("run manifest v2.0 cannot claim source or accepted-evidence bindings")
    if format_version not in POLICY_BOUND_RUN_MANIFEST_FORMAT_VERSIONS and (
        raw_policy is not None or raw_authorizations or raw_used_authorizations
    ):
        raise ResumeError("legacy run manifest cannot claim execution-policy authorization")
    if format_version == "3.0.0":
        if tuple(item.phase_id for item in input_snapshots) != tuple(selected):
            raise ResumeError("run manifest input snapshots do not match phase selection")
        expected_phase_inputs_identity = _sha256_json(
            {item.phase_id: item.snapshot_sha256 for item in input_snapshots}
        )
        if identity.get("phase_inputs_sha256") != expected_phase_inputs_identity:
            raise ResumeError("run manifest phase-input identity is inconsistent")
    elif input_snapshots:
        raise ResumeError("legacy run manifest cannot claim phase input snapshots")
    if execution_policy is not None and tuple(
        item.phase_id for item in execution_policy.phase_modes
    ) != tuple(selected):
        raise ResumeError("run manifest execution-policy phases do not match selection")
    authorization_ids = {item.authorization_id for item in authorizations}
    used_authorization_ids = set(raw_used_authorizations)
    if (
        len(authorization_ids) != len(authorizations)
        or len(used_authorization_ids) != len(raw_used_authorizations)
        or not used_authorization_ids <= authorization_ids
    ):
        raise ResumeError("run manifest execution authorizations are duplicated or inconsistent")
    dry_run = data.get("dry_run") is True
    parsed_phases = [
        _phase_outcome_from_dict(
            value,
            format_version=cast(str, format_version),
            dry_run=dry_run,
        )
        for value in phases
    ]
    if execution_policy is not None:
        policy_modes = {item.phase_id: item.execution_mode for item in execution_policy.phase_modes}
        authorization_map = {item.authorization_id: item for item in authorizations}
        for phase in parsed_phases:
            if phase.execution_mode is not policy_modes.get(phase.phase_id):
                raise ResumeError("run phase execution mode contradicts execution policy")
            if not set(phase.authorization_ids) <= used_authorization_ids or any(
                phase.phase_id not in authorization_map[identity].scope_phase_ids
                for identity in phase.authorization_ids
            ):
                raise ResumeError("run phase authorization inventory is inconsistent")
        if (
            data.get("finished_at")
            and not data.get("error")
            and used_authorization_ids != authorization_ids
        ):
            raise ResumeError("completed run contains an unused execution authorization")
    return RunManifest(
        run_id=layout.run_id,
        started_at=str(data.get("started_at", "")),
        dry_run=dry_run,
        override=data.get("override") is True,
        selected_phases=cast(list[str], selected),
        phases=parsed_phases,
        warnings=[str(value) for value in data.get("warnings", [])],
        stopped_at=str(data.get("stopped_at", "")),
        finished_at=str(data.get("finished_at", "")),
        error=str(data.get("error", "")),
        manifest_format_version=cast(str, format_version),
        execution_identity=dict(identity),
        execution_environment=cast(dict[str, str], raw_environment),
        evidence_manifests=manifest_evidence,
        source_phases=source_phases,
        input_snapshots=input_snapshots,
        execution_policy=execution_policy,
        authorizations=authorizations,
        used_authorization_ids=cast(list[str], raw_used_authorizations),
    )


def _discard_partial_stage(layout: RunLayout, phase_id: str) -> None:
    stage = layout.staging_phase(phase_id)
    if not stage.exists():
        return
    if stage.is_symlink() or has_symlink_component(stage):
        raise ResumeError(f"partial phase staging is unsafe and cannot be discarded: {stage}")
    try:
        stage.resolve().relative_to(layout.staging_root.resolve())
    except ValueError as exc:
        raise ResumeError(f"partial phase staging escapes the run: {stage}") from exc
    shutil.rmtree(stage)


def _discard_unrecorded_finalized_phase(layout: RunLayout, phase_id: str) -> None:
    """Discard a crash-window phase directory that no manifest outcome sealed."""

    phase_dir = layout.sealed_phase(phase_id)
    if not phase_dir.exists():
        return
    if phase_dir.is_symlink() or has_symlink_component(phase_dir):
        raise ResumeError(f"unrecorded finalized phase is unsafe: {phase_dir}")
    try:
        phase_dir.resolve().relative_to(layout.phases_root.resolve())
    except ValueError as exc:
        raise ResumeError(f"unrecorded finalized phase escapes the run: {phase_dir}") from exc
    shutil.rmtree(phase_dir)


# --------------------------------------------------------------------------- #
# runner
# --------------------------------------------------------------------------- #


def _setup_logger(layout: RunLayout, *, append: bool = False) -> logging.Logger:
    layout.logs_dir.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("mining_pipeline")
    logger.setLevel(logging.INFO)
    for handler in logger.handlers:
        handler.close()
    logger.handlers.clear()
    fh = logging.FileHandler(layout.log_path, mode="a" if append else "w", encoding="utf-8")
    fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    logger.addHandler(fh)
    logger.propagate = False
    return logger


def _close_logger(logger: logging.Logger) -> None:
    for handler in logger.handlers:
        handler.flush()
        handler.close()
    logger.handlers.clear()


def _discard_uninitialized_run(layout: RunLayout) -> None:
    """Remove only a newly-created run that cannot carry a startup failure manifest."""

    runs_root = layout.runs_root.resolve()
    run_dir = layout.run_dir.resolve()
    try:
        relative = run_dir.relative_to(runs_root)
    except ValueError as exc:
        raise RunStorageError(f"uninitialized run escapes the runs root: {run_dir}") from exc
    if relative.parts != (layout.run_id,) or run_dir.is_symlink() or has_symlink_component(run_dir):
        raise RunStorageError(f"uninitialized run is unsafe to discard: {run_dir}")
    allowed = {
        "logs",
        "staging",
        "phases",
        "run_manifest.json",
        ".run_manifest.json.tmp",
    }
    unexpected = sorted(path.name for path in run_dir.iterdir() if path.name not in allowed)
    if unexpected:
        raise RunStorageError(
            f"uninitialized run contains unexpected files and was not discarded: {unexpected}"
        )
    for empty_root in (layout.staging_root, layout.phases_root):
        if empty_root.exists() and any(empty_root.iterdir()):
            raise RunStorageError(
                f"uninitialized run contains phase data and was not discarded: {empty_root}"
            )
    shutil.rmtree(run_dir)


def _record_startup_failure(
    *,
    layout: RunLayout,
    logger: logging.Logger,
    exc: Exception,
    resume: bool,
    run_id: str,
    started_at: str,
    dry_run: bool,
    selected_phases: list[str],
    execution_environment: Mapping[str, str],
    evidence_manifests: tuple[EvidenceManifestBinding, ...],
    source_phases: tuple[SourcePhaseBinding, ...],
    input_snapshots: tuple[InputSnapshot, ...],
    execution_policy: ExecutionPolicyBinding,
    authorizations: tuple[ExecutionAuthorization, ...],
) -> None:
    """Close startup resources and retain an unambiguous run state."""

    logger.error("Run startup failed: %s: %s", type(exc).__name__, exc)
    failure_written = resume
    if not resume:
        failure_manifest = RunManifest(
            run_id=run_id,
            started_at=started_at,
            finished_at=datetime.now(UTC).isoformat(),
            dry_run=dry_run,
            override=False,
            selected_phases=selected_phases,
            error=f"{type(exc).__name__}: {exc}",
            execution_environment=dict(execution_environment),
            evidence_manifests=list(evidence_manifests),
            source_phases=list(source_phases),
            input_snapshots=list(input_snapshots),
            execution_policy=execution_policy,
            authorizations=list(authorizations),
        )
        try:
            _write_manifest(layout, failure_manifest)
        except Exception:  # noqa: BLE001 - exact safe cleanup follows below
            failure_written = False
        else:
            failure_written = True
    _close_logger(logger)
    if not failure_written:
        _discard_uninitialized_run(layout)


def _register_phase_evidence(
    *,
    config,
    run_id: str,
    phase_id: str,
    products,
    logger,
) -> None:
    """Register a sealed phase's declared products as support evidence.

    Registration is best-effort and never fails the run: the phase's own outputs are already
    sealed, and refusing to finalise a good run because a downstream convenience could not be
    catalogued would trade a real product for a bookkeeping one. Each failure is logged with the
    product that caused it, so a silently unregistered layer is still visible in the run log.
    """

    if not products:
        return
    sealed_root = f"phases/{phase_id}"
    for product in products:
        try:
            register_pipeline_evidence(
                runs_root=config.runs_root,
                evidence_root=config.evidence_root,
                target_epsg=config.target_epsg,
                source_run_id=run_id,
                artifact_path=f"{sealed_root}/{product.relative_path}",
                layer_name=product.layer_name,
                evidence_role=product.evidence_role,
                origin=EvidenceOrigin.DETERMINISTIC_PIPELINE,
                eligible_phases=product.eligible_phases,
                eligible_modes=product.eligible_modes,
                target_layer_name=product.target_layer_name,
                limitations=product.limitations,
                registered_by="mining_pipeline.pipeline",
                registration_reason=product.registration_reason,
            )
        except Exception as exc:  # noqa: BLE001 - a catalogue failure must not lose a sealed run
            logger.warning(
                "phase %s evidence not registered (%s): %s",
                phase_id,
                product.relative_path,
                exc,
            )
        else:
            logger.info(
                "phase %s registered evidence: %s [%s]",
                phase_id,
                product.relative_path,
                product.evidence_role.value,
            )


def run_pipeline(
    config: ProjectConfig,
    register: list[InputRecord],
    *,
    from_: str | None = None,
    to: str | None = None,
    only: list[str] | None = None,
    dry_run: bool = False,
    override: bool = False,
    run_id: str | None = None,
    resume: bool = False,
    evidence_manifest_ids: list[str] | None = None,
    input_phase_runs: Mapping[str, str] | None = None,
    phase_modes: Mapping[str, str | ExecutionMode] | None = None,
    authorization_paths: list[Path] | None = None,
) -> RunManifest:
    """Execute selected phases in one isolated run directory.

    ``resume=True`` requires an explicit existing ``run_id`` and an exact match of source,
    configuration, methodology, code, and invocation identities. Completed sealed phases are
    verified and never repeated; any partial staging for the first incomplete phase is discarded
    before that phase is restarted from an empty directory.
    """
    if resume and run_id is None:
        raise ResumeError("resume requires an explicit run ID")
    if override:
        raise ExecutionPolicyError(
            "--override is retired; use an exact scoped execution authorization record"
        )
    run_id = validate_run_id(run_id or generate_run_id())

    # Validate the phase selection BEFORE creating the run dir/logger, so a bad --only/--from/--to
    # fails without leaving an orphan run directory (C3).
    selected_ids = select_phase_ids(from_=from_, to=to, only=only)
    selected = build_registry(selected_ids)
    try:
        requested_modes = {
            phase_id: value if isinstance(value, ExecutionMode) else ExecutionMode(value)
            for phase_id, value in dict(phase_modes or {}).items()
        }
    except ValueError as exc:
        raise ExecutionPolicyError("requested phase execution mode is invalid") from exc
    execution_policy = resolve_execution_policy(
        selected_ids,
        dry_run=dry_run,
        requested_modes=requested_modes,
    )
    policy_registry = load_execution_policy()
    execution_modes = {item.phase_id: item.execution_mode for item in execution_policy.phase_modes}
    authorizations = load_execution_authorizations(authorization_paths)
    validate_authorizations_for_run(authorizations, execution_policy)
    used_authorization_ids: set[str] = set()
    validate_execution_roots(config.raw_root, config.output_root, config.runs_root)
    selected_raw_records = _selected_raw_records(config, register, selected) if not dry_run else []
    if selected_raw_records:
        raw_guard.registered_input_index(config.raw_root, selected_raw_records)
    required_sources = _required_external_phases(
        selected_ids,
        dry_run=dry_run,
        execution_modes=execution_modes,
        pending_gate_rules=policy_registry.pending_source_gate_rules,
    )
    optional_sources = _required_external_phases(
        selected_ids,
        dry_run=dry_run,
        execution_modes=execution_modes,
        pending_gate_rules=policy_registry.pending_source_gate_rules,
        dependencies=PHASE_OPTIONAL_INPUT_DEPENDENCIES,
    )
    source_selectors = dict(input_phase_runs or {})
    if not dry_run and "00" in selected_ids:
        if resume:
            recorded_baseline_id = _resume_phase00_baseline_id(
                config.runs_root / run_id / "run_manifest.json"
            )
            supplied_baseline_id = source_selectors.get("00")
            if supplied_baseline_id is not None and supplied_baseline_id != recorded_baseline_id:
                raise ResumeError("resume Phase 00 baseline selector differs from the run manifest")
            if recorded_baseline_id is not None:
                source_selectors["00"] = recorded_baseline_id
        elif "00" not in source_selectors:
            latest_baseline = _latest_phase00_baseline(
                config.runs_root,
                exclude_run_id=run_id,
            )
            if latest_baseline is not None:
                source_selectors["00"] = latest_baseline.binding.source_run_id
        if "00" in source_selectors:
            optional_sources = {**optional_sources, "00": None}
    if run_id in source_selectors.values():
        raise RunStorageError("a run cannot use itself as a predecessor source")
    resolved_source_phases = _resolve_source_phases(
        config.runs_root,
        required_sources,
        source_selectors,
        optional=optional_sources,
    )
    source_phase_bindings = tuple(item.binding for item in resolved_source_phases)
    raw_baseline = (
        next(
            (item for item in resolved_source_phases if item.binding.phase_id == "00"),
            None,
        )
        if "00" in selected_ids
        else None
    )
    evidence_resolver = EvidenceAuthorityResolver(
        runs_root=config.runs_root,
        evidence_root=config.evidence_root,
        target_epsg=config.target_epsg,
    )
    # An explicit selection means "only these", which is what reproducing an exact historical run
    # needs. No selection means "everything the catalogue can resolve for these phases", not
    # "nothing" - the previous default let a phase read a full evidence catalogue, ingest none of
    # it, and seal empty layers behind a passing gate.
    selected_manifest_ids = tuple(evidence_manifest_ids or ()) or (
        evidence_resolver.discover_eligible(selected_ids)
    )
    resolved_evidence = (
        evidence_resolver.resolve_selected(selected_manifest_ids) if selected_manifest_ids else ()
    )
    irrelevant = [
        item.record.evidence_id
        for item in resolved_evidence
        if not set(item.record.eligible_phases) & set(selected_ids)
    ]
    if irrelevant:
        raise EvidenceManifestError(
            f"selected evidence is not eligible for the requested phases: {sorted(irrelevant)}"
        )
    selected_evidence = evidence_bindings(resolved_evidence)
    layout = RunLayout(config.runs_root, run_id)
    with ProjectExecutionLock(config.runs_root, run_id):
        layout.initialize(resume=resume)
        logger = _setup_logger(layout, append=resume)
        # Evidence a phase publishes for later phases, held until the run manifest closes.
        pending_evidence: list[tuple[str, tuple[PhaseEvidenceProduct, ...]]] = []
        started_at = datetime.now(UTC).isoformat()
        environment: dict[str, str] = {}
        input_snapshots: tuple[InputSnapshot, ...] = ()
        try:
            environment = execution_environment()
            input_snapshots = _build_phase_input_snapshots(
                config,
                register,
                selected,
                dry_run=dry_run,
            )
            input_snapshot_by_phase = {item.phase_id: item for item in input_snapshots}
            identity = _execution_identity(
                config,
                register,
                environment=environment,
                selected_phases=selected_ids,
                dry_run=dry_run,
                execution_policy=execution_policy,
                authorizations=authorizations,
                selected_evidence=selected_evidence,
                source_phases=source_phase_bindings,
                input_snapshots=input_snapshots,
            )
            completed_ids: set[str] = set()
            if resume:
                manifest = _load_resume_manifest(layout)
                if (
                    manifest.selected_phases != selected_ids
                    or manifest.dry_run != dry_run
                    or manifest.override
                    or _identity_for_manifest_version(
                        manifest.execution_identity, manifest.manifest_format_version
                    )
                    != _identity_for_manifest_version(identity, manifest.manifest_format_version)
                    or (
                        manifest.manifest_format_version in {"2.3.0", "3.0.0"}
                        and manifest.execution_environment != environment
                    )
                    or manifest.evidence_manifests != list(selected_evidence)
                    or manifest.source_phases != list(source_phase_bindings)
                    or (
                        manifest.manifest_format_version == "3.0.0"
                        and manifest.input_snapshots != list(input_snapshots)
                    )
                    or (
                        manifest.manifest_format_version
                        in POLICY_BOUND_RUN_MANIFEST_FORMAT_VERSIONS
                        and (
                            manifest.execution_policy != execution_policy
                            or manifest.authorizations != list(authorizations)
                        )
                    )
                ):
                    raise ResumeError(
                        "resume identity differs from the recorded sources, configuration, "
                        "methodology, code, or parameters"
                    )
                used_authorization_ids.update(manifest.used_authorization_ids)
                retained: list[PhaseOutcome] = []
                for outcome in manifest.phases:
                    if outcome.phase_id not in selected_ids:
                        raise ResumeError("run manifest contains an unselected phase")
                    if outcome.status not in {"ok", "dry-run"}:
                        break
                    if not layout.sealed_phase(outcome.phase_id).is_dir():
                        raise ResumeError(
                            f"completed Phase {outcome.phase_id} lacks its finalized directory"
                        )
                    sealed_map = {artifact.path: artifact for artifact in outcome.sealed_files}
                    output_map = {artifact.path: artifact for artifact in outcome.output_artifacts}
                    inconsistent = (
                        len(sealed_map) != len(outcome.sealed_files)
                        or len(output_map) != len(outcome.output_artifacts)
                        or not set(outcome.outputs) <= set(sealed_map)
                        or any(
                            sealed_map.get(path) != artifact
                            for path, artifact in output_map.items()
                        )
                    )
                    if dry_run:
                        inconsistent = inconsistent or bool(output_map)
                    else:
                        try:
                            reconcile_declared_output_artifacts(
                                outcome.outputs,
                                outcome.output_artifacts,
                                outcome.sealed_files,
                            )
                        except (ArtifactSealError, ValueError):
                            inconsistent = True
                    if inconsistent:
                        raise ResumeError(
                            f"completed Phase {outcome.phase_id} has an inconsistent file seal"
                        )
                    try:
                        verify_sealed_artifacts(layout, outcome.sealed_files)
                    except RunStorageError as exc:
                        raise ResumeError(str(exc)) from exc
                    retained.append(outcome)
                    completed_ids.add(outcome.phase_id)
                expected_prefix = selected_ids[: len(retained)]
                if [outcome.phase_id for outcome in retained] != expected_prefix:
                    raise ResumeError("completed phases are not a prefix of the selected run")
                if retained and retained[-1].gate_status == GateStatus.BLOCKED.value:
                    if manifest.error:
                        for outcome in retained:
                            if not dry_run:
                                _promote_phase_compatibility(
                                    layout,
                                    outcome.phase_id,
                                    outcome.sealed_files,
                                    _phase_predecessor_bindings(
                                        outcome.phase_id, layout, source_phase_bindings
                                    ),
                                    config=config,
                                    manifest=manifest,
                                    logger=logger,
                                )
                            outcome.error = ""
                        manifest.error = ""
                        manifest.finished_at = datetime.now(UTC).isoformat()
                        _write_manifest(layout, manifest)
                    logger.info("Resume verified a gate-blocked completed run; no work repeated.")
                    _close_logger(logger)
                    return manifest
                if len(retained) == len(selected):
                    if manifest.error:
                        for outcome in retained:
                            if not dry_run:
                                _promote_phase_compatibility(
                                    layout,
                                    outcome.phase_id,
                                    outcome.sealed_files,
                                    _phase_predecessor_bindings(
                                        outcome.phase_id, layout, source_phase_bindings
                                    ),
                                    config=config,
                                    manifest=manifest,
                                    logger=logger,
                                )
                            outcome.error = ""
                        manifest.error = ""
                        manifest.stopped_at = ""
                        manifest.finished_at = datetime.now(UTC).isoformat()
                        _write_manifest(layout, manifest)
                    logger.info("Resume verified a completed run; no work repeated.")
                    _close_logger(logger)
                    return manifest
                manifest.phases = retained
                manifest.stopped_at = ""
                manifest.finished_at = ""
                manifest.error = ""
                for phase_id in selected_ids[len(retained) :]:
                    _discard_partial_stage(layout, phase_id)
                    _discard_unrecorded_finalized_phase(layout, phase_id)
            else:
                manifest = RunManifest(
                    run_id=run_id,
                    started_at=started_at,
                    dry_run=dry_run,
                    override=False,
                    selected_phases=selected_ids,
                    execution_identity=identity,
                    execution_environment=environment,
                    evidence_manifests=list(selected_evidence),
                    source_phases=list(source_phase_bindings),
                    input_snapshots=list(input_snapshots),
                    execution_policy=execution_policy,
                    authorizations=list(authorizations),
                )

            # Persist the immutable run identity before any preflight or phase side effect. A hard
            # interruption during the first phase therefore leaves enough information to validate
            # the resume and discard its partial staging instead of creating an orphaned run.
            _write_manifest(layout, manifest)

            logger.info(
                "Run %s | dry_run=%s resume=%s | phases=%s modes=%s",
                run_id,
                dry_run,
                resume,
                manifest.selected_phases,
                {phase: mode.value for phase, mode in execution_modes.items()},
            )
        except Exception as exc:
            _record_startup_failure(
                layout=layout,
                logger=logger,
                exc=exc,
                resume=resume,
                run_id=run_id,
                started_at=started_at,
                dry_run=dry_run,
                selected_phases=selected_ids,
                execution_environment=environment,
                evidence_manifests=selected_evidence,
                source_phases=source_phase_bindings,
                input_snapshots=input_snapshots,
                execution_policy=execution_policy,
                authorizations=authorizations,
            )
            raise

        # The body runs under try/finally so a startup abort still leaves a machine-readable
        # manifest. The lock covers every filesystem mutation and is always released last.
        try:
            failed_inputs = _failed_snapshot_entries(input_snapshots)
            if failed_inputs:
                raise InputSnapshotError(
                    "configured input inventory failed:\n" + "\n".join(failed_inputs)
                )
            # Path-length pre-flight runs in both modes so dry-run surfaces the risk early.
            manifest.warnings.extend(
                preflight_path_lengths(
                    config,
                    register,
                    dry_run=dry_run,
                    logger=logger,
                    selected_phases=selected_ids,
                    execution_root=layout.staging_root,
                )
            )

            # Real runs require raw data + an unchanged read-only archive; dry runs do not. Phases
            # that never open the archive are not held to it either: Phase 05 reads the acquired
            # campaign and Phase 04 reads upstream phase outputs, so a run selecting only those
            # would otherwise be blocked by an archive neither of them touches.
            raw_phase_ids = [phase.id for phase in selected if phase.consumes_raw_archive]
            reads_raw = bool(raw_phase_ids)
            if not dry_run and not reads_raw:
                logger.info(
                    "Raw-archive preflight skipped: no selected phase reads the registered archive."
                )
            if not dry_run and reads_raw:
                present_names = set(raw_guard.registered_input_index(config.raw_root, register))
                missing = [r.filename for r in register if r.filename not in present_names]
                if missing:
                    acknowledged = _acknowledged_absent(config)
                    unexpected = [m for m in missing if m not in acknowledged]
                    ack = [m for m in missing if m in acknowledged]
                    if ack:
                        logger.warning(
                            "%d acknowledged data gap(s) (manifest-flagged absent): %s",
                            len(ack),
                            ", ".join(ack[:10]),
                        )
                        manifest.warnings.append(
                            f"{len(ack)} acknowledged data gap(s): {', '.join(ack)}"
                        )
                    if unexpected:
                        gap_records = tuple(
                            item
                            for item in authorizations
                            if item.action is AuthorizationAction.DATA_GAP_ACKNOWLEDGEMENT
                            and item.subject in {f"raw-input:{name}" for name in unexpected}
                        )
                        subjects = {item.subject for item in gap_records}
                        fully_covered = all(
                            f"raw-input:{name}" in subjects
                            and set(raw_phase_ids)
                            <= {
                                phase
                                for item in gap_records
                                if item.subject == f"raw-input:{name}"
                                for phase in item.scope_phase_ids
                            }
                            for name in unexpected
                        )
                        if not fully_covered:
                            msg = _missing_raw_message(unexpected, register, present_names, config)
                            logger.error(msg)
                            raise MissingRawDataError(msg)
                        used_authorization_ids.update(item.authorization_id for item in gap_records)
                        manifest.warnings.append(
                            f"{len(unexpected)} explicitly acknowledged raw input gap(s): "
                            f"{', '.join(unexpected)}"
                        )
                verify_raw_integrity(
                    config,
                    baseline=raw_baseline,
                    authorizations=authorizations,
                    selected_phases=raw_phase_ids,
                    used_authorization_ids=used_authorization_ids,
                    logger=logger,
                )

            source_phase_output_artifacts = {
                item.binding.phase_id: item.output_artifacts for item in resolved_source_phases
            }
            if not dry_run:
                for completed in manifest.phases:
                    if completed.phase_id not in completed_ids:
                        continue
                    source_phase_output_artifacts[completed.phase_id] = (
                        reconcile_declared_output_artifacts(
                            completed.outputs,
                            completed.output_artifacts,
                            completed.sealed_files,
                        )
                    )

            ctx = RunContext(
                config=config,
                register=register,
                run_id=run_id,
                dry_run=dry_run,
                override=False,
                logger=logger,
                run_isolated=True,
                execution_modes=execution_modes,
                resolved_evidence=resolved_evidence,
                source_phase_dirs={
                    item.binding.phase_id: item.phase_dir for item in resolved_source_phases
                },
                source_phase_run_ids={
                    item.binding.phase_id: item.binding.source_run_id
                    for item in resolved_source_phases
                },
                source_phase_output_artifacts=source_phase_output_artifacts,
            )
            operational_exception_controls = policy_registry.operational_exception_controls

            for phase_index, phase in enumerate(selected):
                if phase.id in completed_ids:
                    continue
                refreshed_sources = _resolve_source_phases(
                    config.runs_root,
                    required_sources,
                    source_selectors,
                    optional=optional_sources,
                )
                if tuple(item.binding for item in refreshed_sources) != source_phase_bindings:
                    raise RunStorageError(
                        "selected predecessor-run identities changed after run initialization"
                    )
                ctx.source_phase_dirs = {
                    item.binding.phase_id: item.phase_dir for item in refreshed_sources
                }
                ctx.source_phase_run_ids = {
                    item.binding.phase_id: item.binding.source_run_id for item in refreshed_sources
                }
                if evidence_resolver is not None:
                    refreshed = evidence_resolver.resolve_selected(selected_manifest_ids)
                    if evidence_bindings(refreshed) != selected_evidence:
                        raise EvidenceManifestError(
                            "selected evidence manifest bytes changed after run initialization"
                        )
                    ctx.resolved_evidence = refreshed
                outcome = PhaseOutcome(
                    phase_id=phase.id,
                    name=phase.name,
                    mode=phase.mode,
                    execution_mode=execution_modes[phase.id],
                    status="pending",
                    authorization_ids=sorted(
                        item.authorization_id
                        for item in authorizations
                        if item.authorization_id in used_authorization_ids
                        and phase.id in item.scope_phase_ids
                    ),
                )
                decision: GateDecision | None = None
                finalized = False
                try:
                    prepare_staging_phase(layout, phase.id)
                    ctx.active_phase_id = phase.id
                    phase.prepare(ctx)
                    result = phase.run(ctx)
                    outcome.ingest_failures = [
                        failure.as_dict() for failure in phase.ingest_failures()
                    ]
                    refreshed_input = _build_phase_input_snapshots(
                        config,
                        register,
                        [phase],
                        dry_run=dry_run,
                    )[0]
                    if refreshed_input != input_snapshot_by_phase[phase.id]:
                        raise InputSnapshotError(
                            f"Phase {phase.id} configured inputs changed during execution"
                        )
                    after_evidence = evidence_resolver.resolve_selected(selected_manifest_ids)
                    if evidence_bindings(after_evidence) != selected_evidence:
                        raise EvidenceManifestError(
                            "selected evidence manifest bytes changed while the phase was running"
                        )
                    ctx.resolved_evidence = after_evidence
                    for note in phase.pending_notes():
                        if note not in result.messages:
                            result.log(note)
                    after_sources = _resolve_source_phases(
                        config.runs_root,
                        required_sources,
                        source_selectors,
                        optional=optional_sources,
                    )
                    if tuple(item.binding for item in after_sources) != source_phase_bindings:
                        raise RunStorageError(
                            "selected predecessor-run bytes changed while the phase was running"
                        )
                    outcome.status = result.status
                    outcome.execution_status = (
                        "complete" if result.status in {"ok", "dry-run", "stub"} else result.status
                    )
                    declared_outputs = list(result.outputs)
                    report = phase.qaqc(ctx)
                    phase.apply_product_contract(report, ctx)
                    _apply_automated_pending_policy(report, execution_modes[phase.id])
                    qaqc_path = _write_phase_qaqc(ctx, phase, report)
                    declared_outputs.append(qaqc_path)
                    phase.finalize_after_qaqc(ctx, report, qaqc_path)
                    outcome.qaqc_passed = report.passed
                    outcome.qaqc_pending = report.has_pending
                    outcome.evidence_status = (
                        "invalid"
                        if report.has_failures
                        else "data_gap"
                        if report.has_pending or outcome.ingest_failures
                        else "complete"
                    )
                    outcome.pending_human_review_or_qaqc_count = sum(
                        item.decision is Decision.PENDING for item in report.items
                    )
                    decision = phase.gate(report, ctx)
                    if decision.status is GateStatus.BLOCKED:
                        failed_items = tuple(
                            item.item for item in report.items if item.decision is Decision.FAIL
                        )
                        matching_controls = tuple(
                            item
                            for item in operational_exception_controls
                            if item.phase_id == phase.id
                            and item.qaqc_items == failed_items
                            and execution_modes[phase.id] in item.permitted_modes
                        )
                        if len(matching_controls) > 1:
                            raise ExecutionPolicyError(
                                f"execution policy ambiguously classifies Phase {phase.id} gate"
                            )
                        subject = (
                            phase_gate_subject(phase.id, matching_controls[0].control_id)
                            if matching_controls
                            else None
                        )
                        matching_exceptions = tuple(
                            item
                            for item in authorizations
                            if item.action is AuthorizationAction.OPERATIONAL_EXCEPTION
                            and item.subject == subject
                            and phase.id in item.scope_phase_ids
                            and item.resulting_permitted_mode is execution_modes[phase.id]
                        )
                        if len(matching_exceptions) > 1:
                            raise ExecutionPolicyError(
                                f"multiple operational exceptions claim Phase {phase.id} gate"
                            )
                        if matching_exceptions:
                            authorization = matching_exceptions[0]
                            used_authorization_ids.add(authorization.authorization_id)
                            outcome.authorization_ids.append(authorization.authorization_id)
                            outcome.authorization_ids.sort()
                            decision = GateDecision(
                                phase.id,
                                GateStatus.GO,
                                "AUTHORIZED OPERATIONAL EXCEPTION - " + decision.reason,
                                overridden=True,
                            )
                    if not report.passed and not dry_run and not decision.overridden:
                        decision = GateDecision(
                            phase.id,
                            GateStatus.BLOCKED,
                            "QA/QC failed before artifact sealing: " + decision.reason,
                        )
                    outcome.gate_status = decision.status.value
                    outcome.gate_reason = decision.reason
                    outcome.gate_overridden = decision.overridden
                    outcome.gate_provisional = decision.provisional
                    outcome.advance_allowed = _can_advance(decision)
                    if not report.passed and not dry_run and not decision.overridden:
                        outcome.status = "qaqc-failed"
                        outcome.execution_status = "failed"
                        outcome.evidence_status = "invalid"
                        outcome.outputs = []
                    else:
                        finalized_outputs, artifacts, sealed_files = seal_and_finalize_phase(
                            layout,
                            phase.id,
                            declared_outputs,
                            # Phase 00 mirrors registered raw inputs into directories named after
                            # this area's evidence groups. They are copies of raw, not
                            # deliverables, and only the area config knows what they are called.
                            working_copy_dirs=[group.name for group in config.evidence_groups],
                        )
                        finalized = True
                        outcome.outputs = [
                            path.relative_to(layout.run_dir).as_posix()
                            for path in finalized_outputs
                        ]
                        outcome.sealed_files = list(sealed_files)
                        if not dry_run:
                            outcome.output_artifacts = list(artifacts)
                            ctx.source_phase_output_artifacts[phase.id] = artifacts
                            pending_evidence.append(
                                (phase.id, tuple(getattr(result, "evidence_products", ())))
                            )
                            _promote_phase_compatibility(
                                layout,
                                phase.id,
                                outcome.sealed_files,
                                _phase_predecessor_bindings(
                                    phase.id, layout, source_phase_bindings
                                ),
                                config=config,
                                manifest=manifest,
                                logger=logger,
                            )
                    for msg in result.messages:
                        logger.info("Phase %s: %s", phase.id, msg)
                    logger.info(
                        "Phase %s gate: %s (%s)",
                        phase.id,
                        decision.status.value,
                        decision.reason,
                    )
                except Exception as exc:  # noqa: BLE001 - preserve the phase's seal authority
                    error = f"{type(exc).__name__}: {exc}"
                    if finalized:
                        # Compatibility views and logging cannot undo an immutable phase seal.
                        warning = (
                            f"Phase {phase.id} sealed successfully but post-seal bookkeeping "
                            f"failed: {error}"
                        )
                        manifest.warnings.append(warning)
                        logger.warning(warning)
                    else:
                        outcome.ingest_failures = [
                            failure.as_dict() for failure in phase.ingest_failures()
                        ]
                        not_implemented = isinstance(exc, NotImplementedError)
                        outcome.status = "not-implemented" if not_implemented else "error"
                        outcome.execution_status = "failed"
                        outcome.evidence_status = "invalid"
                        outcome.advance_allowed = False
                        outcome.gate_status = GateStatus.BLOCKED.value
                        outcome.gate_reason = "Execution failed before artifact sealing: " + error
                        outcome.gate_overridden = False
                        outcome.gate_provisional = False
                        outcome.outputs = []
                        outcome.output_artifacts = []
                        outcome.sealed_files = []
                        outcome.error = str(exc) if not_implemented else error
                        manifest.error = error
                        manifest.phases.append(outcome)
                        manifest.stopped_at = phase.id
                        logger.exception("Phase %s errored", phase.id)
                        _write_manifest(layout, manifest)
                        break
                finally:
                    ctx.active_phase_id = None

                manifest.phases.append(outcome)
                _write_manifest(layout, manifest)

                if outcome.status == "qaqc-failed":
                    manifest.stopped_at = phase.id
                    manifest.error = f"Phase {phase.id} QA/QC failed before artifact sealing"
                    logger.warning("Phase %s QA/QC failed; unsealed staging retained.", phase.id)
                    break
                if not dry_run and decision is not None and not _can_advance(decision):
                    next_phase_id = (
                        selected[phase_index + 1].id if phase_index + 1 < len(selected) else None
                    )
                    if _can_feed_pending_gate_consumer(
                        source_phase_id=phase.id,
                        consumer_phase_id=next_phase_id,
                        decision=decision,
                        qaqc_passed=outcome.qaqc_passed,
                        qaqc_pending=outcome.qaqc_pending,
                        execution_modes=execution_modes,
                        rules=policy_registry.pending_source_gate_rules,
                    ):
                        assert next_phase_id is not None
                        logger.warning(
                            "Phase %s scientific gate remains blocked; continuing only to "
                            "Phase %s in %s mode with provisional support evidence.",
                            phase.id,
                            next_phase_id,
                            execution_modes[next_phase_id].value,
                        )
                    else:
                        manifest.stopped_at = phase.id
                        logger.warning(
                            "Phase %s gate blocked advance; stopping (%s).",
                            phase.id,
                            decision.reason,
                        )
                        break
            unused_authorizations = sorted(
                {item.authorization_id for item in authorizations} - used_authorization_ids
            )
            if unused_authorizations:
                raise ExecutionPolicyError(
                    f"selected execution authorization was not applicable: {unused_authorizations}"
                )
            manifest.used_authorization_ids = sorted(used_authorization_ids)
        except Exception as exc:  # startup abort — record it in the manifest, then re-raise
            manifest.error = f"{type(exc).__name__}: {exc}"
            raise
        finally:
            manifest.finished_at = datetime.now(UTC).isoformat()
            try:
                _write_manifest(layout, manifest)
                # Only now. A pipeline-run evidence record binds the source run's manifest, and
                # that manifest is not a valid authority until it carries finished_at - so a
                # product declared at seal time can only be catalogued after the run closes.
                for evidence_phase_id, products in pending_evidence:
                    _register_phase_evidence(
                        config=config,
                        run_id=run_id,
                        phase_id=evidence_phase_id,
                        products=products,
                        logger=logger,
                    )
            finally:
                _close_logger(logger)

        return manifest


def _apply_automated_pending_policy(report: QAQCReport, mode: ExecutionMode) -> None:
    """Mark automated gaps as non-blocking without rewriting their factual decision."""

    if mode is not ExecutionMode.AUTOMATED:
        return
    suffix = "Owner-directed automated execution records this as a data gap, not a gate blocker."
    for item in report.items:
        if item.decision is Decision.PENDING and suffix not in item.note:
            item.note = f"{item.note.rstrip()} {suffix}".strip()


def _can_advance(decision: GateDecision) -> bool:
    return decision.status is GateStatus.GO or decision.overridden


def _promote_phase_compatibility(
    layout: RunLayout,
    phase_id: str,
    artifacts: Iterable[RunOutputArtifact],
    predecessor_bindings: Mapping[str, str] | Iterable[SourcePhaseBinding],
    *,
    config: ProjectConfig,
    manifest: RunManifest,
    logger: logging.Logger,
) -> Path | None:
    """Best-effort projection of an already sealed phase into the mutable current view."""

    try:
        return promote_phase_to_current(
            layout,
            phase_id,
            config.output_root,
            artifacts,
            predecessor_bindings,
        )
    except Exception as exc:  # noqa: BLE001 - compatibility failure cannot invalidate the seal
        warning = (
            f"Phase {phase_id} sealed successfully but was not promoted to the mutable current "
            f"view: {type(exc).__name__}: {exc}"
        )
        if warning not in manifest.warnings:
            manifest.warnings.append(warning)
        logger.warning(warning)
        return None


def _write_phase_qaqc(ctx: RunContext, phase: Phase, report) -> Path:
    name = f"{ctx.config.register_prefix}_Phase{phase.id}_QAQC_Log.xlsx"
    path = ctx.phase_dir(phase.id) / name
    report.write_xlsx(path)
    return path


def _write_manifest(layout: RunLayout, manifest: RunManifest) -> Path:
    path = layout.manifest_path
    temporary = layout.run_dir / ".run_manifest.json.tmp"
    temporary.write_text(
        json.dumps(manifest.as_dict(), indent=2) + "\n",
        encoding="utf-8",
    )
    temporary.replace(path)
    return path


def load_project(
    config_path: Path | str = "config/areas/buduunkhad.json",
) -> tuple[ProjectConfig, list[InputRecord]]:
    """Convenience loader returning ``(config, register)``."""
    config = load_config(config_path)
    register = load_register(config.register_path)
    return config, register
