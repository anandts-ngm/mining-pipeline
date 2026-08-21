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
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

from mining_pipeline import __version__
from mining_pipeline.config import InputRecord, ProjectConfig, load_config, load_register
from mining_pipeline.core import paths, raw_guard, registers, winpath
from mining_pipeline.core.environment_identity import execution_environment
from mining_pipeline.core.evidence_manifest import (
    EvidenceAuthorityResolver,
    EvidenceManifestBinding,
    EvidenceManifestError,
    EvidenceOrigin,
    PhaseEvidenceProduct,
    evidence_bindings,
    register_pipeline_evidence,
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
from mining_pipeline.core.qaqc import Decision, QAQCReport
from mining_pipeline.core.raw_guard import RawIntegrityError
from mining_pipeline.core.run_artifacts import RunOutputArtifact, has_symlink_component, sha256_file
from mining_pipeline.core.run_storage import (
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
    verify_sealed_artifacts,
)
from mining_pipeline.phases.base import Phase, RunContext
from mining_pipeline.phases.phase00_archive import PHASE as Phase00
from mining_pipeline.phases.phase01_data_audit import PHASE as Phase01
from mining_pipeline.phases.phase02_remote_sensing import PHASE as Phase02
from mining_pipeline.phases.phase03_geology_synthesis import PHASE as Phase03
from mining_pipeline.phases.phase04_prospect_ranking import PHASE as Phase04
from mining_pipeline.phases.phase05_drone_lidar import PHASE as Phase05
from mining_pipeline.phases.phase06_recon_pxrf import PHASE as Phase06
from mining_pipeline.phases.phase07_rock_chip_sampling import PHASE as Phase07
from mining_pipeline.phases.phase08_orientation_geochem import PHASE as Phase08
from mining_pipeline.phases.phase09_soil_grid import PHASE as Phase09
from mining_pipeline.phases.phase10_integration import PHASE as Phase10
from mining_pipeline.phases.phase11_followup import PHASE as Phase11
from mining_pipeline.phases.phase99_deliverables import PHASE as Phase99

# Ordered phase classes (the registry).
PHASE_CLASSES: list[type[Phase]] = [
    Phase00,
    Phase01,
    Phase02,
    Phase03,
    Phase04,
    Phase05,
    Phase06,
    Phase07,
    Phase08,
    Phase09,
    Phase10,
    Phase11,
    Phase99,
]

PHASE_ORDER: list[str] = [c.id for c in PHASE_CLASSES]

# Exact predecessor phases whose run-local artifacts are read by each implemented real phase.
# A dependency selected earlier in the same run resolves locally; every other dependency requires
# an explicit source-run binding. Stubs and dry runs have no external predecessor requirements.
PHASE_INPUT_DEPENDENCIES: dict[str, frozenset[str]] = {
    "01": frozenset({"00"}),
    "02": frozenset({"00", "01"}),
    "03": frozenset({"00", "01"}),
    "04": frozenset({"01", "03"}),
}

# Predecessors a phase will read when they are available and run without when they are not. Phase
# 05 draws Phase 04 prospects into its field-planning package as an overlay, but the survey products
# do not depend on them: an exploration area whose campaign is processed before any desktop ranking
# exists still produces a complete Phase 05 result, with the overlay absent and recorded as absent.
PHASE_OPTIONAL_INPUT_DEPENDENCIES: dict[str, frozenset[str]] = {
    "05": frozenset({"04"}),
}


def build_registry() -> list[Phase]:
    """Instantiate every registered phase in workflow order."""
    return [cls() for cls in PHASE_CLASSES]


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
        if self.manifest_format_version == "2.3.0":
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
        return [p for p in registry if p.id in wanted]

    if from_ and from_.zfill(2) not in PHASE_ORDER:
        raise SelectionError(f"Unknown phase id: --from {from_}")
    if to and to.zfill(2) not in PHASE_ORDER:
        raise SelectionError(f"Unknown phase id: --to {to}")
    start = PHASE_ORDER.index(from_.zfill(2)) if from_ else 0
    end = PHASE_ORDER.index(to.zfill(2)) if to else len(PHASE_ORDER) - 1
    if start > end:
        raise SelectionError(f"--from {from_} comes after --to {to}")
    selected_ids = PHASE_ORDER[start : end + 1]
    return [p for p in registry if p.id in selected_ids]


def validate_raw_inputs(register: list[InputRecord], raw_root: Path) -> list[str]:
    """Return the registered filenames that are absent from ``raw_root``."""
    present = set(
        raw_guard.unique_basename_index(raw_root, required={r.filename for r in register})
    )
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
    from mining_pipeline.core.ingest import acknowledged_absent, load_manifest

    return acknowledged_absent(load_manifest(mpath))


def _manifest_present_names(config: ProjectConfig) -> set[str]:
    """Filenames the manifest records as PRESENT in the canonical archive (status 'matched')."""
    mpath = config.manifest_path
    if not (mpath and mpath.exists()):
        return set()
    from mining_pipeline.core.ingest import load_manifest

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
    authorizations: tuple[ExecutionAuthorization, ...],
    selected_phases: list[str],
    used_authorization_ids: set[str],
    logger: logging.Logger,
) -> raw_guard.IntegrityResult | None:
    """Verify raw_root against the Phase 00 SHA-256 baseline, if one exists.

    Enforces the read-only invariant across runs: if a raw file changed or vanished
    since it was archived, a real run stops loudly unless exact raw-identity transition records
    cover every selected phase. Returns the result, or ``None`` when there is no baseline yet.
    """
    expected = registers.read_checksum_register_csv(baseline_checksum_path(config))
    if not expected:
        return None
    result = raw_guard.verify_against(config.raw_root, expected)
    if result.ok:
        logger.info("Raw integrity OK vs baseline (%d files).", len(expected))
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


def candidate_output_paths(
    config: ProjectConfig,
    register: list[InputRecord],
    *,
    execution_root: Path | None = None,
) -> list[Path]:
    """Representative paths the pipeline will create (for the length pre-flight).

    Dominated by the 79 working copies (which hold the longest filenames) plus the
    known Phase 01 GIS deliverables.
    """
    out: list[Path] = []
    archive = (
        execution_root / "00"
        if execution_root is not None
        else paths.phase_dir(config.output_root, "00")
    )
    for r in register:
        out.append(archive / r.evidence_group / r.filename)
    p1 = (
        execution_root / "01"
        if execution_root is not None
        else paths.phase_dir(config.output_root, "01")
    )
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
        candidate_output_paths(config, register, execution_root=execution_root), limit=limit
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


def _project_configuration_identity(config: ProjectConfig) -> str:
    data = config.model_dump(mode="json", context={"config_serialization_version": "ai-v1"})
    data.pop("base_dir", None)
    return _sha256_json(data)


def _methodology_contract_identity(config: ProjectConfig) -> str:
    records: list[dict[str, object]] = []
    for root in (
        config.base_dir / "config" / "methodology",
        config.base_dir / "docs" / "methodology",
    ):
        if not root.is_dir():
            continue
        for path in sorted(value for value in root.rglob("*") if value.is_file()):
            relative = path.relative_to(config.base_dir).as_posix()
            records.append(
                {
                    "path": relative,
                    "sha256": sha256_file(path),
                    "size_bytes": path.stat().st_size,
                }
            )
    return _sha256_json(records)


def _code_identity() -> str:
    root = Path(__file__).resolve().parent
    records: list[dict[str, object]] = []
    if root.is_dir():
        for path in sorted(root.rglob("*.py")):
            records.append(
                {
                    "path": path.relative_to(root).as_posix(),
                    "sha256": sha256_file(path),
                }
            )
    return f"{__version__}:{_sha256_json(records)}"


def _source_inventory_identity(config: ProjectConfig, register: list[InputRecord]) -> str:
    index = raw_guard.unique_basename_index(
        config.raw_root, required={item.filename for item in register}
    )
    records: list[dict[str, object]] = []
    for item in sorted(register, key=lambda value: value.no):
        path = index.get(item.filename)
        records.append(
            {
                "no": item.no,
                "evidence_group": item.evidence_group,
                "filename": item.filename,
                "present": path is not None,
                "sha256": sha256_file(path) if path is not None else None,
                "size_bytes": path.stat().st_size if path is not None else None,
            }
        )
    return _sha256_json(records)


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
        "source_inventory_sha256": _source_inventory_identity(config, register),
        "input_register_sha256": _sha256_json(register_data),
        "project_configuration_sha256": _project_configuration_identity(config),
        "methodology_contract_sha256": _methodology_contract_identity(config),
        "code_version": _code_identity(),
        "environment_sha256": _sha256_json(environment),
        "parameters_sha256": _sha256_json(parameters),
        "execution_policy_sha256": execution_policy.policy_sha256,
    }
    if "05" in selected_phases and not dry_run:
        from mining_pipeline.core.drone_survey import SurveyLayoutSpec, source_tree_identity

        configured = config.phase05_survey
        identity["phase05_source_inventory_sha256"] = (
            source_tree_identity(
                config.phase05_source_root,
                survey=SurveyLayoutSpec(
                    block_pattern=configured.block_pattern,
                    expected_block_count=configured.expected_block_count,
                    block_range=configured.block_range,
                    original_exports_prefix=configured.original_exports_prefix,
                    colour_ortho_prefix=configured.colour_ortho_prefix,
                    final_dem_prefix=configured.final_dem_prefix,
                ),
            )
            if config.phase05_source_root is not None
            else _sha256_json({"phase05_source": "not-configured"})
        )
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


def _identity_for_manifest_version(
    identity: Mapping[str, str], format_version: str
) -> dict[str, str]:
    value = dict(identity)
    if format_version != "2.3.0":
        value.pop("environment_sha256", None)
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
        raise ResumeError("only run-isolated v2 manifests can be resumed")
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
        or not all(
            isinstance(key, str) and isinstance(value, str)
            for key, value in raw_environment.items()
        )
    ):
        raise ResumeError("run manifest execution identity is malformed")
    if format_version == "2.3.0" and not raw_environment:
        raise ResumeError("run manifest execution environment is missing")
    if format_version != "2.3.0" and raw_environment:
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
                registered_by="owner-approved",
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
    registry = build_registry()
    selected = select_phases(registry, from_=from_, to=to, only=only)

    selected_ids = [phase.id for phase in selected]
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
    if not dry_run:
        # Ambiguity only matters for the names the register has to bind; a shared README
        # in two subject folders is not an input and must not refuse the archive.
        raw_guard.unique_basename_index(
            config.raw_root, required={item.filename for item in register}
        )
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
    if run_id in source_selectors.values():
        raise RunStorageError("a run cannot use itself as a predecessor source")
    resolved_source_phases = _resolve_source_phases(
        config.runs_root,
        required_sources,
        source_selectors,
        optional=optional_sources,
    )
    source_phase_bindings = tuple(item.binding for item in resolved_source_phases)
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
        environment = execution_environment()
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
        )
        completed_ids: set[str] = set()
        if resume:
            manifest = _load_resume_manifest(layout)
            if (
                manifest.selected_phases != selected_ids
                or manifest.dry_run != dry_run
                or manifest.override
                or manifest.execution_identity
                != _identity_for_manifest_version(identity, manifest.manifest_format_version)
                or (
                    manifest.manifest_format_version == "2.3.0"
                    and manifest.execution_environment != environment
                )
                or manifest.evidence_manifests != list(selected_evidence)
                or manifest.source_phases != list(source_phase_bindings)
                or (
                    manifest.manifest_format_version in POLICY_BOUND_RUN_MANIFEST_FORMAT_VERSIONS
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
                        sealed_map.get(path) != artifact for path, artifact in output_map.items()
                    )
                )
                if dry_run:
                    inconsistent = inconsistent or bool(output_map)
                else:
                    inconsistent = inconsistent or set(outcome.outputs) != set(output_map)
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
                            promote_phase_to_current(
                                layout,
                                outcome.phase_id,
                                config.output_root,
                                outcome.sealed_files,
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
                            promote_phase_to_current(
                                layout,
                                outcome.phase_id,
                                config.output_root,
                                outcome.sealed_files,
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
                started_at=datetime.now(UTC).isoformat(),
                dry_run=dry_run,
                override=False,
                selected_phases=selected_ids,
                execution_identity=identity,
                execution_environment=environment,
                evidence_manifests=list(selected_evidence),
                source_phases=list(source_phase_bindings),
                execution_policy=execution_policy,
                authorizations=list(authorizations),
            )

        # Persist the immutable run identity before any preflight or phase side effect. A hard
        # interruption during the first phase therefore leaves enough information to validate the
        # resume and discard its partial staging instead of creating an orphaned, ambiguous run.
        _write_manifest(layout, manifest)

        logger.info(
            "Run %s | dry_run=%s resume=%s | phases=%s modes=%s",
            run_id,
            dry_run,
            resume,
            manifest.selected_phases,
            {phase: mode.value for phase, mode in execution_modes.items()},
        )

        # The body runs under try/finally so a startup abort still leaves a machine-readable
        # manifest. The lock covers every filesystem mutation and is always released last.
        try:
            # Path-length pre-flight runs in both modes so dry-run surfaces the risk early.
            manifest.warnings.extend(
                preflight_path_lengths(
                    config,
                    register,
                    dry_run=dry_run,
                    logger=logger,
                    execution_root=layout.staging_root,
                )
            )

            # Real runs require raw data + an unchanged read-only archive; dry runs do not. Phases
            # that never open the archive are not held to it either: Phase 05 reads the acquired
            # campaign and Phase 04 reads upstream phase outputs, so a run selecting only those
            # would otherwise be blocked by an archive neither of them touches.
            reads_raw = any(phase.consumes_raw_archive for phase in selected)
            if not dry_run and not reads_raw:
                logger.info(
                    "Raw-archive preflight skipped: no selected phase reads the registered archive."
                )
            if not dry_run and reads_raw:
                present_names = set(
                    raw_guard.unique_basename_index(
                        config.raw_root, required={r.filename for r in register}
                    )
                )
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
                            and set(selected_ids)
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
                    authorizations=authorizations,
                    selected_phases=selected_ids,
                    used_authorization_ids=used_authorization_ids,
                    logger=logger,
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
                    for note in phase.pending_notes():
                        if note not in result.messages:
                            result.log(note)
                    after_sources = _resolve_source_phases(
                        config.runs_root,
                        required_sources,
                        source_selectors,
                    )
                    if tuple(item.binding for item in after_sources) != source_phase_bindings:
                        raise RunStorageError(
                            "selected predecessor-run bytes changed while the phase was running"
                        )
                    outcome.status = result.status
                    declared_outputs = list(result.outputs)
                    report = phase.qaqc(ctx)
                    _apply_automated_pending_policy(report, execution_modes[phase.id])
                    qaqc_path = _write_phase_qaqc(ctx, phase, report)
                    declared_outputs.append(qaqc_path)
                    outcome.qaqc_passed = report.passed
                    outcome.qaqc_pending = report.has_pending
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
                    outcome.gate_status = decision.status.value
                    outcome.gate_reason = decision.reason
                    outcome.gate_overridden = decision.overridden
                    outcome.gate_provisional = decision.provisional
                    if not report.passed and not dry_run and not decision.overridden:
                        outcome.status = "qaqc-failed"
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
                            pending_evidence.append(
                                (phase.id, tuple(getattr(result, "evidence_products", ())))
                            )
                            promote_phase_to_current(
                                layout,
                                phase.id,
                                config.output_root,
                                outcome.sealed_files,
                            )
                    for msg in result.messages:
                        logger.info("Phase %s: %s", phase.id, msg)
                    logger.info(
                        "Phase %s gate: %s (%s)",
                        phase.id,
                        decision.status.value,
                        decision.reason,
                    )
                except NotImplementedError as exc:
                    outcome.status = "not-implemented"
                    outcome.outputs = []
                    outcome.output_artifacts = []
                    outcome.sealed_files = []
                    outcome.error = str(exc)
                    manifest.error = f"NotImplementedError: {exc}"
                    manifest.phases.append(outcome)
                    manifest.stopped_at = phase.id
                    logger.warning("Phase %s not implemented: %s", phase.id, exc)
                    _write_manifest(layout, manifest)
                    break
                except Exception as exc:  # noqa: BLE001 - record + stop the run
                    if not finalized:
                        outcome.status = "error"
                        outcome.outputs = []
                        outcome.output_artifacts = []
                        outcome.sealed_files = []
                    outcome.error = f"{type(exc).__name__}: {exc}"
                    manifest.error = outcome.error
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
    """Keep missing work visible without turning owner-cleared automation into a provisional run."""

    if mode is not ExecutionMode.AUTOMATED:
        return
    suffix = "Owner-directed automated execution records this as a data gap, not a gate blocker."
    for item in report.items:
        if item.decision is Decision.PENDING:
            item.decision = Decision.NA
            item.note = f"{item.note.rstrip()} {suffix}".strip()


def _can_advance(decision: GateDecision) -> bool:
    return decision.status is GateStatus.GO or decision.overridden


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
    config_path: Path | str = "config/areas/buduunkhad.yaml",
    *,
    ai_config_path: Path | str | None = None,
) -> tuple[ProjectConfig, list[InputRecord]]:
    """Convenience loader returning ``(config, register)``."""
    config = load_config(config_path, ai_config_path=ai_config_path)
    register = load_register(config.register_path)
    return config, register
