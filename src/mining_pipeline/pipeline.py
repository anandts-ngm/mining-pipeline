"""Phase registry and the ordered pipeline runner.

Runs phases in order 00 -> 99, honouring the decision gate before advancing,
supporting explicit execution modes and immutable scoped authorizations, and writing a per-run
log plus a top-level run manifest.
"""

from __future__ import annotations

import json
import logging
import shutil
from collections.abc import Collection, Mapping, Sequence
from contextlib import ExitStack, suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

from mining_pipeline import __version__
from mining_pipeline.config import InputRecord, ProjectConfig, load_config, load_register
from mining_pipeline.core.datasets import paths, raw_guard, registers, winpath
from mining_pipeline.core.datasets.code_identity import CODE_IDENTITY_ALGORITHM, scoped_code_digest
from mining_pipeline.core.datasets.environment_identity import execution_environment
from mining_pipeline.core.datasets.evidence import (
    EvidenceExecutionMode,
    EvidenceManifestBinding,
    EvidenceManifestError,
    EvidenceOrigin,
    EvidenceRole,
    PhaseEvidenceProduct,
    evidence_bindings,
)
from mining_pipeline.core.datasets.fingerprints import sha256_bytes, sha256_json
from mining_pipeline.core.datasets.raw_guard import RawIntegrityError
from mining_pipeline.core.datasets.run_artifacts import has_symlink_component
from mining_pipeline.core.datasets.run_records import (
    RunStorageError,
    SourcePhaseBinding,
    validate_run_id,
)
from mining_pipeline.core.execution_policy import (
    AuthorizationAction,
    ExecutionAuthorization,
    ExecutionMode,
    ExecutionPolicyBinding,
    ExecutionPolicyError,
    PendingSourceGateRule,
    load_execution_authorizations,
    load_execution_policy,
    resolve_execution_policy,
    validate_authorizations_for_run,
)
from mining_pipeline.core.gates import GateStatus
from mining_pipeline.core.methodology import methodology_resource_bytes
from mining_pipeline.core.qaqc import Decision
from mining_pipeline.engine.input_discovery import phase_input_candidates
from mining_pipeline.engine.input_snapshot import (
    InputCandidate,
    InputHashCache,
    InputSnapshot,
    InputSnapshotError,
    InputStatus,
    build_input_snapshot,
)
from mining_pipeline.engine.phase_registry import (
    EXECUTABLE_PHASES,
    PHASE_ORDER,
    build_registry,
    phase_spec,
)
from mining_pipeline.engine.storage.evidence_manifest import (
    EvidenceAuthorityResolver,
    register_pipeline_evidence,
)
from mining_pipeline.engine.storage.run_manifest import (
    PhaseOutcome,
    RunManifest,
    load_run_manifest,
    run_consumers,
)
from mining_pipeline.engine.storage.run_storage import (
    ProjectExecutionLock,
    ResolvedSourcePhase,
    RunLayout,
    generate_run_id,
    prepare_staging_phase,
    resolve_source_phase,
    seal_and_finalize_phase,
    validate_execution_roots,
)
from mining_pipeline.phases.base import Phase, RunContext
from mining_pipeline.strict_json import json_facts, parse_json

# --------------------------------------------------------------------------- #
# selection & validation
# --------------------------------------------------------------------------- #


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
        operations_only = sorted(wanted - set(EXECUTABLE_PHASES))
        if operations_only:
            raise SelectionError(
                f"Phase(s) {operations_only} run only their registered operations; "
                "select one with --workflow"
            )
        return [phase_id for phase_id in EXECUTABLE_PHASES if phase_id in wanted]

    if from_ and from_.zfill(2) not in PHASE_ORDER:
        raise SelectionError(f"Unknown phase id: --from {from_}")
    if to and to.zfill(2) not in PHASE_ORDER:
        raise SelectionError(f"Unknown phase id: --to {to}")
    start = PHASE_ORDER.index(from_.zfill(2)) if from_ else 0
    end = PHASE_ORDER.index(to.zfill(2)) if to else len(PHASE_ORDER) - 1
    if start > end:
        raise SelectionError(f"--from {from_} comes after --to {to}")
    selected = [
        phase_id for phase_id in PHASE_ORDER[start : end + 1] if phase_id in EXECUTABLE_PHASES
    ]
    if not selected:
        raise SelectionError(
            "the selected range holds only phases that run registered operations; "
            "select one with --workflow"
        )
    return selected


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


_CHECKSUM_REGISTER = "SHA-256_Checksum_Register.csv"
_HASH_CACHE_NAME = ".input-hash-cache.sqlite3"


def _warn(manifest: RunManifest, warning: str) -> None:
    if warning not in manifest.warnings:
        manifest.warnings.append(warning)


def _check_registered_raw_inputs(
    config: ProjectConfig,
    records: list[InputRecord],
    *,
    raw_phase_ids: list[str],
    authorizations: tuple[ExecutionAuthorization, ...],
    used_authorization_ids: set[str],
    manifest: RunManifest,
    logger: logging.Logger,
) -> dict[str, str]:
    """Stop a real run on unexplained missing raw inputs; return authorized gaps and their basis.

    A gap the raw manifest records as absent from the canonical archive is reported and allowed.
    Any other absent input needs a DataGapAcknowledgement for every raw-consuming phase about to
    execute; the acknowledgement becomes the recorded basis for treating that absence as known.
    """

    present = set(raw_guard.registered_input_index(config.raw_root, records))
    missing = [record.filename for record in records if record.filename not in present]
    if not missing:
        return {}
    documented = _acknowledged_absent(config)
    acknowledged = [name for name in missing if name in documented]
    unexpected = [name for name in missing if name not in documented]
    if acknowledged:
        logger.warning(
            "%d acknowledged data gap(s) (manifest-flagged absent): %s",
            len(acknowledged),
            ", ".join(acknowledged[:10]),
        )
        _warn(manifest, f"{len(acknowledged)} acknowledged data gap(s): {', '.join(acknowledged)}")
    if not unexpected:
        return {}
    basis: dict[str, str] = {}
    covering_ids: set[str] = set()
    for name in unexpected:
        covering = [
            item
            for item in authorizations
            if item.action is AuthorizationAction.DATA_GAP_ACKNOWLEDGEMENT
            and item.subject == f"raw-input:{name}"
        ]
        scoped = {phase for item in covering for phase in item.scope_phase_ids}
        if not covering or not set(raw_phase_ids) <= scoped:
            message = _missing_raw_message(unexpected, records, present, config)
            logger.error(message)
            raise MissingRawDataError(message)
        basis[name] = ", ".join(sorted(item.authorization_id for item in covering))
        covering_ids.update(item.authorization_id for item in covering)
    used_authorization_ids.update(covering_ids)
    _warn(
        manifest,
        f"{len(unexpected)} explicitly acknowledged raw input gap(s): {', '.join(unexpected)}",
    )
    return basis


def verify_raw_integrity(
    config: ProjectConfig,
    *,
    baseline: ResolvedSourcePhase | None,
    records: Collection[InputRecord],
    authorizations: tuple[ExecutionAuthorization, ...],
    selected_phases: list[str],
    used_authorization_ids: set[str],
    logger: logging.Logger,
) -> raw_guard.IntegrityResult | None:
    """Verify the registered raw closure against an immutable sealed Phase 00 baseline.

    Enforces the read-only invariant across runs: if an archived raw file changed or vanished
    since the baseline sealed it, a real run stops unless an exact RawIdentityTransition covers
    every raw-consuming phase about to execute. An archive identity is the SHA-256 of the compact,
    key-sorted JSON object mapping each archive-relative path to its file SHA-256: the old one over
    the baseline register, the new one over the closure Phase 00 would archive now. Returns the
    comparison, or ``None`` when no baseline exists yet.
    """
    if baseline is None:
        return None
    expected = registers.read_checksum_register_csv(baseline.phase_dir / _CHECKSUM_REGISTER)
    if not expected:
        raise RawIntegrityError(
            f"sealed Phase 00 baseline {baseline.binding.source_run_id} lacks checksums"
        )
    result = raw_guard.verify_registered_checksums(config.raw_root, expected)
    if result.ok:
        logger.info(
            "Raw integrity OK vs sealed Phase 00 run %s (%d files).",
            baseline.binding.source_run_id,
            len(expected),
        )
        return result
    message = (
        f"Raw integrity check failed vs sealed Phase 00 run {baseline.binding.source_run_id}: "
        f"{result.summary()}. changed={result.mismatched[:5]} missing={result.missing[:5]}. "
        "Create an exact data-custodian RawIdentityTransition before changing the baseline."
    )
    old_identity = sha256_json(expected)
    new_identity = sha256_json(raw_guard.archived_source_checksums(config.raw_root, records))
    matching = tuple(
        item
        for item in authorizations
        if item.action is AuthorizationAction.RAW_IDENTITY_TRANSITION
        and item.subject == "raw-archive"
        and item.old_identity_sha256 == old_identity
        and item.new_identity_sha256 == new_identity
    )
    covered = {phase for item in matching for phase in item.scope_phase_ids}
    if matching and set(selected_phases) <= covered:
        used_authorization_ids.update(item.authorization_id for item in matching)
        logger.warning(
            "Scoped raw identity transition accepted for %s; old=%s new=%s. %s",
            selected_phases,
            old_identity,
            new_identity,
            message,
        )
        return result
    message += f" (current identity {new_identity}; baseline identity {old_identity})"
    logger.error(message)
    raise RawIntegrityError(message)


def _latest_phase00_baseline(
    runs_root: Path,
    *,
    exclude_run_id: str,
    cache: InputHashCache | None = None,
) -> ResolvedSourcePhase | None:
    """Return the most recently finished run whose sealed Phase 00 is a valid baseline."""

    root = Path(runs_root)
    if not root.is_dir():
        return None
    candidates: list[tuple[datetime, str]] = []
    for manifest_path in root.glob("*/run_manifest.json"):
        if manifest_path.parent.name == exclude_run_id:
            continue
        try:
            data = parse_json(manifest_path.read_bytes(), label="run manifest")
            if not isinstance(data, dict) or data.get("workflow") is not None:
                continue
            phases = data.get("phases")
            if not isinstance(phases, list) or not any(
                isinstance(item, dict)
                and item.get("phase_id") == "00"
                and item.get("status") == "ok"
                for item in phases
            ):
                continue
            finished = datetime.fromisoformat(str(data.get("finished_at", "")))
            if finished.tzinfo is None:
                continue
        except (KeyError, OSError, TypeError, ValueError):
            continue
        candidates.append((finished, manifest_path.parent.name))
    for _finished, candidate_run_id in sorted(candidates, reverse=True):
        try:
            return resolve_source_phase(
                root,
                "00",
                candidate_run_id,
                require_advance=True,
                require_qaqc_passed=True,
                cache=cache,
            )
        except (RunStorageError, ValueError):
            continue
    return None


def _raw_baseline(
    config: ProjectConfig,
    *,
    run_id: str,
    selected: bool,
    selector: str | None,
    recorded: RunManifest | None,
    dry_run: bool,
    cache: InputHashCache,
) -> ResolvedSourcePhase | None:
    if not selected:
        if selector is not None:
            raise RunStorageError("a raw baseline requires inputs from the raw archive")
        return None
    if recorded is not None:
        previous = next(
            (item.source_run_id for item in recorded.source_phases if item.phase_id == "00"),
            None,
        )
        if selector is not None and selector != previous:
            raise ResumeError("resume Phase 00 baseline selector differs from the run manifest")
        selector = previous
    if selector is not None:
        return resolve_source_phase(
            config.runs_root,
            "00",
            selector,
            require_advance=True,
            require_qaqc_passed=True,
            cache=cache,
        )
    if not dry_run and recorded is None:
        return _latest_phase00_baseline(config.runs_root, exclude_run_id=run_id, cache=cache)
    return None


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
    return sha256_json(data)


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
                "sha256": sha256_bytes(payload),
                "size_bytes": len(payload),
            }
        )
    return sha256_json(records)


def _code_identity(selected_phases: list[str]) -> str:
    modules = (phase_spec(phase_id).module for phase_id in selected_phases)
    seeds = {
        "mining_pipeline.pipeline",
        "mining_pipeline.phases.base",
        *(module for module in modules if module is not None),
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
    return sha256_json(raw_entries)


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
        "input_register_sha256": sha256_json(register_data),
        "project_configuration_sha256": _project_configuration_identity(config, selected_phases),
        "methodology_contract_sha256": _methodology_contract_identity(selected_phases),
        "code_version": _code_identity(selected_phases),
        "environment_sha256": sha256_json(environment),
        "parameters_sha256": sha256_json(parameters),
        "execution_policy_sha256": execution_policy.policy_sha256,
        "phase_inputs_sha256": sha256_json(
            {item.phase_id: item.snapshot_sha256 for item in input_snapshots}
        ),
    }
    if authorizations:
        identity["authorizations_sha256"] = sha256_json(
            [item.model_dump(mode="json") for item in authorizations]
        )
    if selected_evidence:
        identity["evidence_manifests_sha256"] = sha256_json(
            [item.model_dump(mode="json") for item in selected_evidence]
        )
    if source_phases:
        identity["source_phases_sha256"] = sha256_json(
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
            try:
                candidates = (
                    cast(Any, phase).input_candidates()
                    if hasattr(phase, "input_candidates")
                    else phase_input_candidates(
                        config, register, phase, raw_index=raw_index, dry_run=dry_run
                    )
                )
            except Exception as exc:
                candidates = (
                    InputCandidate(
                        source_key=f"phase:{phase.id}",
                        configured_path="configured phase inputs",
                        status=InputStatus.FAILED,
                        reason=f"{type(exc).__name__}: {exc}",
                    ),
                )
            snapshots.append(build_input_snapshot(phase.id, candidates, cache=cache))
    return tuple(snapshots)


def _selected_raw_records(
    config: ProjectConfig, register: list[InputRecord], selected: list[Phase]
) -> list[InputRecord]:
    selected_nos: set[int] = set()
    for phase in selected:
        if not phase.consumes_raw_archive:
            continue
        if phase.id == "00":
            selected_nos.update(item.no for item in register)
        elif phase.input_numbers and config.input_register.phase_binding == "pinned":
            wanted = set(phase.input_numbers)
            selected_nos.update(item.no for item in register if item.no in wanted)
        else:
            selected_nos.update(item.no for item in register if item.primary_phase == phase.id)
    return [item for item in register if item.no in selected_nos]


def _raw_consuming_phases(
    config: ProjectConfig, selected: list[Phase], snapshots: tuple[InputSnapshot, ...]
) -> list[Phase]:
    """Include native-operation dependencies, even when they bypass the input register."""

    root = paths.logical_path(config.raw_root)
    snapshots_by_phase = {snapshot.phase_id: snapshot for snapshot in snapshots}
    consumers = []
    for phase in selected:
        entries = snapshots_by_phase[phase.id].entries
        raw_input = any(
            entry.status in {InputStatus.CONSUMED, InputStatus.MISSING}
            and paths.logical_path(
                Path(entry.resolved_path or entry.configured_path)
            ).is_relative_to(root)
            for entry in entries
        )
        if phase.consumes_raw_archive or raw_input:
            consumers.append(phase)
    return consumers


def _failed_snapshot_entries(snapshots: tuple[InputSnapshot, ...]) -> list[str]:
    return [
        f"Phase {snapshot.phase_id} {','.join(entry.source_keys)}: {entry.reason}"
        for snapshot in snapshots
        for entry in snapshot.entries
        if entry.status is InputStatus.FAILED
    ]


def _strict_facts(value: Mapping[str, object]) -> dict[str, object]:
    """Phase facts as strict JSON: a missing measurement is ``null``, never NaN."""

    facts = json_facts(dict(value))
    if not isinstance(facts, dict):
        return {}
    # The round trip turns enum and other str/int subclasses into the plain values a reader of
    # the written manifest sees, so the in-memory record equals the one on disk.
    return cast(dict[str, object], json.loads(json.dumps(facts, allow_nan=False)))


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


def _source_gate_modes(
    selected_ids: Sequence[str],
    declared_by_phase: Mapping[str, frozenset[str]],
    selectors: Mapping[str, str],
    execution_modes: Mapping[str, ExecutionMode],
    rules: tuple[PendingSourceGateRule, ...],
) -> dict[str, ExecutionMode | None]:
    """For each predecessor selector, the provisional source mode its consumers accept.

    ``None`` means the source must be allowed to advance. A strict consumer always wins when one
    external source feeds several selected phases: a provisional bridge for one consumer must
    never weaken another.
    """

    modes: dict[str, ExecutionMode | None] = {}
    for source_phase_id in selectors:
        accepted = {
            _pending_source_mode(
                rules,
                source_phase_id=source_phase_id,
                consumer_phase_id=consumer,
                execution_modes=execution_modes,
            )
            for consumer in selected_ids
            if source_phase_id in declared_by_phase.get(consumer, frozenset())
        }
        modes[source_phase_id] = accepted.pop() if len(accepted) == 1 else None
    return modes


def _resolve_sources(
    runs_root: Path,
    selectors: Mapping[str, str],
    gate_modes: Mapping[str, ExecutionMode | None],
    *,
    cache: InputHashCache | None,
) -> tuple[ResolvedSourcePhase, ...]:
    resolved: list[ResolvedSourcePhase] = []
    for phase_id, source_run_id in sorted(selectors.items()):
        pending_mode = gate_modes.get(phase_id)
        source = resolve_source_phase(
            runs_root,
            phase_id,
            source_run_id,
            require_advance=pending_mode is None,
            require_qaqc_passed=True,
            cache=cache,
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
    gate_status: str,
    qaqc_passed: bool,
    qaqc_pending: bool,
    execution_modes: Mapping[str, ExecutionMode],
    rules: tuple[PendingSourceGateRule, ...],
) -> bool:
    if (
        consumer_phase_id is None
        or gate_status != GateStatus.BLOCKED.value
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


def _gate_stop(
    phases: Sequence[PhaseOutcome],
    selected_ids: Sequence[str],
    execution_modes: Mapping[str, ExecutionMode],
    rules: tuple[PendingSourceGateRule, ...],
) -> str:
    """The first sealed phase whose gate stops its successors, or ``""``."""

    for outcome in phases:
        if outcome.status != "ok" or outcome.advance_allowed:
            continue
        index = list(selected_ids).index(outcome.phase_id)
        consumer = selected_ids[index + 1] if index + 1 < len(selected_ids) else None
        if not _can_feed_pending_gate_consumer(
            source_phase_id=outcome.phase_id,
            consumer_phase_id=consumer,
            gate_status=outcome.gate_status,
            qaqc_passed=outcome.qaqc_passed,
            qaqc_pending=outcome.qaqc_pending,
            execution_modes=execution_modes,
            rules=rules,
        ):
            return outcome.phase_id
    return ""


def _recorded_evidence_products(
    outcome: PhaseOutcome, logger: logging.Logger
) -> tuple[PhaseEvidenceProduct, ...]:
    """Evidence products a completed phase declared, read back from its run record."""

    recorded = outcome.facts.get("evidence_products")
    if not isinstance(recorded, list):
        return ()
    products: list[PhaseEvidenceProduct] = []
    for entry in recorded:
        try:
            if not isinstance(entry, dict):
                raise TypeError("evidence product record is not an object")
            item = cast(dict[str, Any], entry)
            values: dict[str, Any] = {
                "relative_path": str(item["relative_path"]),
                "layer_name": str(item["layer_name"]),
                "evidence_role": EvidenceRole(item["evidence_role"]),
                "eligible_phases": tuple(str(value) for value in item["eligible_phases"]),
                "eligible_modes": tuple(
                    EvidenceExecutionMode(value) for value in item["eligible_modes"]
                ),
                "limitations": tuple(str(value) for value in item.get("limitations", ())),
            }
            if item.get("target_layer_name") is not None:
                values["target_layer_name"] = str(item["target_layer_name"])
            if item.get("registration_reason"):
                values["registration_reason"] = str(item["registration_reason"])
            products.append(PhaseEvidenceProduct(**values))
        except (KeyError, TypeError, ValueError) as exc:
            logger.warning(
                "Phase %s recorded an unreadable evidence product: %s", outcome.phase_id, exc
            )
    return tuple(products)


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


def _discard_unrecordable_new_run(layout: RunLayout) -> None:
    root = layout.run_dir
    if (
        not root.is_dir()
        or has_symlink_component(root)
        or root.resolve().parent != layout.runs_root.resolve()
        or layout.manifest_path.exists()
    ):
        return
    # A failed startup owns only these initial files and empty directories. Anything else
    # could be unrelated work or a completed artifact and must survive cleanup.
    allowed_files = {layout.log_path, root / ".run_manifest.json.tmp"}
    allowed_directories = {layout.logs_dir, layout.staging_root, layout.phases_root}
    for path in root.rglob("*"):
        if has_symlink_component(path) or (path.is_file() and path not in allowed_files):
            return
        if path.is_dir() and path not in allowed_directories:
            return
    shutil.rmtree(root)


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
    run_id: str | None = None,
    resume: bool = False,
    evidence_manifest_ids: list[str] | None = None,
    input_phase_runs: Mapping[str, str] | None = None,
    workflow: str | None = None,
    spec: Path | None = None,
    authorization_paths: list[Path] | None = None,
) -> RunManifest:
    """Execute phases or one registered operation through one sealed lifecycle.

    Failed physical prerequisites stop only their dependent calculations. Independent phases
    continue and every omission remains explicit in the run record; a sealed phase whose gate
    forbids advance stops the run. Resume verifies existing seals and identities before reusing
    any completed work, and is refused for a run that other runs or the evidence catalogue bind.
    """
    if resume and run_id is None:
        raise ResumeError("resume requires an explicit run ID")
    selected: list[Phase]
    workflow_binding: dict[str, object] | None
    operation = None
    if workflow is not None:
        if from_ is not None or to is not None or only is not None or spec is None:
            raise SelectionError("--workflow requires --spec and excludes phase selectors")
        from mining_pipeline.engine.workflows.operations import resolve_operation

        operation = resolve_operation(workflow, spec)
        operation.bind_context(config, register)
        selected = [operation]
        selected_ids = [operation.id]
        workflow_binding = dict(operation.binding)
        declared_by_phase = {
            operation.id: frozenset(operation.required_predecessors)
            | frozenset(operation.optional_predecessors)
        }
    else:
        if spec is not None:
            raise SelectionError("--spec requires --workflow")
        selected_ids = select_phase_ids(from_=from_, to=to, only=only)
        selected = build_registry(selected_ids)
        workflow_binding = None
        declared_by_phase = {
            item: phase_spec(item).required_predecessors | phase_spec(item).optional_predecessors
            for item in selected_ids
        }
    run_id = validate_run_id(run_id or generate_run_id())
    layout = RunLayout(config.runs_root, run_id)
    validate_execution_roots(config.raw_root, config.output_root, config.runs_root)
    selectors = dict(input_phase_runs or {})
    if run_id in selectors.values():
        raise RunStorageError("a run cannot use itself as a predecessor source")
    # Operations bind their baseline separately from scientific predecessors. Their resolved
    # input snapshot decides whether they read the archive, including native-spec dependencies.
    baseline_selector = (
        selectors.pop("00")
        if ("00" in selected_ids or operation is not None) and "00" in selectors
        else None
    )
    undeclared = sorted(set(selectors) - set().union(*declared_by_phase.values()))
    if undeclared:
        if workflow is not None:
            raise RunStorageError(
                f"operation {workflow} does not declare predecessor phases {undeclared}; "
                "it reads only the inputs named in its specification"
            )
        raise RunStorageError(f"unrelated predecessor selectors: {undeclared}")
    policy = resolve_execution_policy(selected_ids, dry_run=dry_run)
    modes = {item.phase_id: item.execution_mode for item in policy.phase_modes}
    gate_rules = load_execution_policy().pending_source_gate_rules
    authorizations = load_execution_authorizations(authorization_paths)
    validate_authorizations_for_run(authorizations, policy)
    recorded: RunManifest | None = None
    if resume:
        try:
            recorded = load_run_manifest(layout, for_resume=True, verify=False)
        except RunStorageError as exc:
            raise ResumeError(str(exc)) from exc
    with ExitStack() as resources:
        hash_cache = resources.enter_context(InputHashCache(config.runs_root / _HASH_CACHE_NAME))
        gate_modes = _source_gate_modes(
            selected_ids, declared_by_phase, selectors, modes, gate_rules
        )
        sources = _resolve_sources(config.runs_root, selectors, gate_modes, cache=hash_cache)
        resolver = EvidenceAuthorityResolver(
            runs_root=config.runs_root,
            evidence_root=config.evidence_root,
            target_epsg=config.target_epsg,
            cache=hash_cache,
        )
        discovery_warnings: list[str] = []
        if evidence_manifest_ids:
            evidence_ids = tuple(evidence_manifest_ids)
        elif recorded is not None:
            # A resumed run keeps the selection it recorded. Rediscovering would let evidence
            # registered since the first attempt change the identity of half-finished work.
            evidence_ids = tuple(item.manifest_id for item in recorded.evidence_manifests)
        else:
            discovery = resolver.discover(selected_ids)
            evidence_ids = discovery.selected
            discovery_warnings = [
                f"Evidence manifest {manifest_id} was skipped because it no longer resolves: "
                f"{reason}"
                for manifest_id, reason in discovery.skipped
            ]
        evidence = resolver.resolve_selected(evidence_ids) if evidence_ids else ()
        if any(not set(item.record.eligible_phases) & set(selected_ids) for item in evidence):
            raise EvidenceManifestError(
                "selected evidence is not eligible for the requested workflow"
            )
        bindings = evidence_bindings(evidence)
        pending_evidence: list[tuple[str, tuple[PhaseEvidenceProduct, ...]]] = []
        with ProjectExecutionLock(config.runs_root, run_id):
            if resume:
                consumers = [
                    *(f"run {item}" for item in run_consumers(config.runs_root, run_id)),
                    *(f"evidence manifest {item}" for item in resolver.consumers_of_run(run_id)),
                ]
                if consumers:
                    raise ResumeError(
                        f"run {run_id} cannot be resumed: {', '.join(consumers)} bind its "
                        "recorded manifest bytes, which resuming would rewrite; start a new run "
                        "instead"
                    )
            selector_snapshots = None
            selector_baseline = None
            if operation is not None and baseline_selector is not None:
                # An explicit baseline is an input selector, so reject an unrelated selector
                # before creating a run. The same captured inputs bind the admitted execution.
                selector_snapshots = _build_phase_input_snapshots(
                    config, register, selected, dry_run=False
                )
                selector_baseline = _raw_baseline(
                    config,
                    run_id=run_id,
                    selected=bool(_raw_consuming_phases(config, selected, selector_snapshots)),
                    selector=baseline_selector,
                    recorded=recorded,
                    dry_run=dry_run,
                    cache=hash_cache,
                )
            layout.initialize(resume=resume)
            logger = _setup_logger(layout, append=resume)
            manifest = RunManifest(
                run_id,
                datetime.now(UTC).isoformat(),
                dry_run,
                False,
                selected_ids,
                execution_policy=policy,
                authorizations=list(authorizations),
                workflow=workflow_binding,
            )
            finalize_manifest = not resume
            original_failure: Exception | None = None
            discard_unrecordable = False
            used_authorization_ids: set[str] = set()
            try:
                environment = execution_environment()
                manifest.execution_environment = environment
                snapshots = (
                    selector_snapshots
                    if selector_snapshots is not None
                    else _build_phase_input_snapshots(config, register, selected, dry_run=False)
                )
                manifest.input_snapshots = list(snapshots)
                archive_consumers = _raw_consuming_phases(config, selected, snapshots)
                baseline = (
                    selector_baseline
                    if selector_snapshots is not None
                    else _raw_baseline(
                        config,
                        run_id=run_id,
                        selected=bool(archive_consumers),
                        selector=baseline_selector,
                        recorded=recorded,
                        dry_run=dry_run,
                        cache=hash_cache,
                    )
                )
                source_bindings = tuple(
                    sorted(
                        (
                            *(item.binding for item in sources),
                            *((baseline.binding,) if baseline is not None else ()),
                        ),
                        key=lambda item: item.phase_id,
                    )
                )
                identity = _execution_identity(
                    config,
                    register,
                    environment=environment,
                    selected_phases=selected_ids,
                    dry_run=dry_run,
                    execution_policy=policy,
                    authorizations=authorizations,
                    selected_evidence=bindings,
                    source_phases=source_bindings,
                    input_snapshots=snapshots,
                )
                if operation is not None and workflow_binding is not None:
                    identity["workflow_sha256"] = sha256_json(workflow_binding)
                    identity["workflow_code_sha256"] = scoped_code_digest(operation.code_modules)
                completed: dict[str, PhaseOutcome] = {}
                if resume:
                    try:
                        recorded = load_run_manifest(layout, for_resume=True, cache=hash_cache)
                    except RunStorageError as exc:
                        raise ResumeError(str(exc)) from exc
                    if (
                        recorded.selected_phases != selected_ids
                        or recorded.dry_run != dry_run
                        or recorded.execution_identity != identity
                        or recorded.workflow != workflow_binding
                    ):
                        differing = sorted(
                            key
                            for key in set(identity) | set(recorded.execution_identity)
                            if identity.get(key) != recorded.execution_identity.get(key)
                        )
                        raise ResumeError(
                            "resume identity differs from sources, configuration, software, "
                            f"scientific contracts or parameters (differing: {differing})"
                        )
                    manifest = recorded
                    used_authorization_ids.update(recorded.used_authorization_ids)
                    completed = {
                        item.phase_id: item for item in recorded.phases if item.status == "ok"
                    }
                    # Products a completed phase declared are registered when this attempt
                    # closes: no catalogue entry binds a resumable run, so none were registered.
                    for outcome in completed.values():
                        products = _recorded_evidence_products(outcome, logger)
                        if products and not dry_run:
                            pending_evidence.append((outcome.phase_id, products))
                    gate_stop = _gate_stop(recorded.phases, selected_ids, modes, gate_rules)
                    if len(completed) == len(selected) or dry_run or gate_stop:
                        if not dry_run and manifest.error:
                            manifest.error = ""
                            manifest.stopped_at = gate_stop
                            manifest.finished_at = datetime.now(UTC).isoformat()
                            _write_manifest(layout, manifest)
                            blocked = "gate-blocked " if manifest.stopped_at else ""
                            logger.info(
                                "Resume verified a %scompleted run; no work repeated.", blocked
                            )
                        for phase_id, products in pending_evidence:
                            _register_phase_evidence(
                                config=config,
                                run_id=run_id,
                                phase_id=phase_id,
                                products=products,
                                logger=logger,
                            )
                        return manifest
                    for phase in selected:
                        if phase.id not in completed:
                            _discard_partial_stage(layout, phase.id)
                            _discard_unrecorded_finalized_phase(layout, phase.id)
                    finalize_manifest = True
                    manifest.error = ""
                    manifest.stopped_at = ""
                    manifest.finished_at = ""
                manifest.execution_identity = identity
                manifest.execution_environment = environment
                manifest.input_snapshots = list(snapshots)
                manifest.evidence_manifests = list(bindings)
                manifest.source_phases = list(source_bindings)
                manifest.authorizations = list(authorizations)
                for warning in discovery_warnings:
                    _warn(manifest, warning)
                _write_manifest(layout, manifest)
                if dry_run:
                    manifest.warnings.extend(
                        f"Phase {item.phase_id} {entry.status}: {entry.configured_path}: {entry.reason}"
                        for item in snapshots
                        for entry in item.entries
                        if entry.status in {InputStatus.MISSING, InputStatus.FAILED}
                    )
                    return manifest
                manifest.warnings.extend(
                    preflight_path_lengths(
                        config,
                        register,
                        dry_run=False,
                        logger=logger,
                        selected_phases=selected_ids,
                        execution_root=layout.staging_root,
                    )
                )
                # Only phases still to execute are held to the raw archive. A phase that never
                # opens it is not blocked by it, and a phase completed in an earlier attempt was
                # checked then; the resume identity already binds the raw inventory it read.
                raw_phases = [phase for phase in archive_consumers if phase.id not in completed]
                acknowledged_gaps: dict[str, str] = {}
                if raw_phases:
                    raw_phase_ids = [phase.id for phase in raw_phases]
                    raw_records = _selected_raw_records(config, register, raw_phases)
                    if raw_records:
                        acknowledged_gaps = _check_registered_raw_inputs(
                            config,
                            raw_records,
                            raw_phase_ids=raw_phase_ids,
                            authorizations=authorizations,
                            used_authorization_ids=used_authorization_ids,
                            manifest=manifest,
                            logger=logger,
                        )
                    verify_raw_integrity(
                        config,
                        baseline=baseline,
                        records=register,
                        authorizations=authorizations,
                        selected_phases=raw_phase_ids,
                        used_authorization_ids=used_authorization_ids,
                        logger=logger,
                    )
                # Every supported authorization is consumed by the raw checks above, before any
                # phase writes; one that matched nothing must not ride along as unexplained
                # permission on the record.
                unused = sorted(
                    {item.authorization_id for item in authorizations} - used_authorization_ids
                )
                if unused:
                    raise ExecutionPolicyError(
                        f"selected execution authorization was not applicable: {unused}"
                    )
                manifest.used_authorization_ids = sorted(used_authorization_ids)
                ctx = RunContext(
                    config,
                    register,
                    run_id,
                    logger=logger,
                    run_isolated=True,
                    execution_modes=modes,
                    resolved_evidence=evidence,
                    source_phase_dirs={item.binding.phase_id: item.phase_dir for item in sources},
                    source_phase_run_ids={
                        item.binding.phase_id: item.binding.source_run_id for item in sources
                    },
                    source_phase_output_artifacts={
                        item.binding.phase_id: item.output_artifacts for item in sources
                    },
                    acknowledged_raw_gaps=acknowledged_gaps,
                )
                for source in sources:
                    ctx.phase_records[source.binding.phase_id] = dict(source.phase_record)
                for pid, outcome in completed.items():
                    ctx.source_phase_output_artifacts[pid] = tuple(outcome.output_artifacts)
                    ctx.phase_records[pid] = outcome.as_dict()
                snapshot_by_phase = {item.phase_id: item for item in snapshots}
                source_identities = tuple(item.binding for item in sources)
                for index, phase in enumerate(selected):
                    if phase.id in completed:
                        continue
                    outcome = PhaseOutcome(
                        phase.id,
                        phase.name,
                        phase.mode,
                        modes[phase.id],
                        "pending",
                        authorization_ids=sorted(
                            item.authorization_id
                            for item in authorizations
                            if item.authorization_id in used_authorization_ids
                            and phase.id in item.scope_phase_ids
                        ),
                    )
                    finalized = False
                    try:
                        required = (
                            getattr(
                                phase,
                                "required_predecessors",
                                phase_spec(phase.id).required_predecessors,
                            )
                            if workflow is not None
                            else phase_spec(phase.id).required_predecessors
                        )
                        unavailable = sorted(
                            pid for pid in required if pid not in ctx.source_phase_output_artifacts
                        )
                        if unavailable:
                            raise RunStorageError(
                                f"prerequisite evidence is unavailable: phases {', '.join(unavailable)}"
                            )
                        failed = _failed_snapshot_entries((snapshot_by_phase[phase.id],))
                        if failed:
                            raise InputSnapshotError(
                                "configured inputs could not be inventoried: " + "; ".join(failed)
                            )
                        refreshed = _resolve_sources(
                            config.runs_root, selectors, gate_modes, cache=hash_cache
                        )
                        if tuple(item.binding for item in refreshed) != source_identities:
                            raise RunStorageError(
                                "predecessor-run identities changed after initialization"
                            )
                        if evidence_bindings(resolver.resolve_selected(evidence_ids)) != bindings:
                            raise EvidenceManifestError(
                                "selected evidence changed after initialization"
                            )
                        prepare_staging_phase(layout, phase.id)
                        ctx.active_phase_id = phase.id
                        phase.prepare(ctx)
                        result = phase.run(ctx)
                        if (
                            _build_phase_input_snapshots(config, register, [phase], dry_run=False)[
                                0
                            ]
                            != snapshot_by_phase[phase.id]
                        ):
                            raise InputSnapshotError("configured inputs changed during execution")
                        if evidence_bindings(resolver.resolve_selected(evidence_ids)) != bindings:
                            raise EvidenceManifestError(
                                "selected evidence changed during execution"
                            )
                        after_sources = _resolve_sources(
                            config.runs_root, selectors, gate_modes, cache=hash_cache
                        )
                        if tuple(item.binding for item in after_sources) != source_identities:
                            raise RunStorageError("predecessor-run bytes changed during execution")
                        outcome.ingest_failures = [
                            item.as_dict() for item in phase.ingest_failures()
                        ]
                        outcome.facts = _strict_facts(result.facts)
                        messages = list(dict.fromkeys([*result.messages, *phase.pending_notes()]))
                        outcome.facts["messages"] = messages
                        report = phase.qaqc(ctx)
                        phase.apply_product_contract(report, ctx)
                        qaqc_path = _write_phase_qaqc(ctx, phase, report)
                        phase.finalize_after_qaqc(ctx, report, qaqc_path)
                        outcome.facts["qaqc"] = [item.as_row() for item in report.items]
                        outcome.facts = _strict_facts(outcome.facts)
                        outcome.qaqc_passed = report.passed
                        outcome.qaqc_pending = report.has_pending
                        outcome.pending_human_review_or_qaqc_count = sum(
                            item.decision is Decision.PENDING for item in report.items
                        )
                        outcome.evidence_status = (
                            "invalid"
                            if report.has_failures
                            else "data_gap"
                            if report.has_pending or outcome.ingest_failures
                            else "complete"
                        )
                        decision = phase.gate(report, ctx)
                        if not report.passed:
                            raise RunStorageError("deterministic QA/QC failed: " + decision.reason)
                        outcome.status = result.status
                        outcome.execution_status = "complete"
                        outcome.gate_status = decision.status.value
                        outcome.gate_reason = decision.reason
                        outcome.gate_provisional = decision.provisional
                        outcome.advance_allowed = decision.can_advance
                        sealed_outputs, artifacts, sealed = seal_and_finalize_phase(
                            layout,
                            phase.id,
                            [*result.outputs, qaqc_path],
                            working_copy_dirs=[item.name for item in config.evidence_groups],
                        )
                        # From here the phase is immutably sealed. A later failure is bookkeeping
                        # and must not rewrite the outcome into one that contradicts the seal.
                        finalized = True
                        outcome.outputs = [
                            path.relative_to(layout.run_dir).as_posix() for path in sealed_outputs
                        ]
                        outcome.output_artifacts = list(artifacts)
                        outcome.sealed_files = list(sealed)
                        ctx.source_phase_output_artifacts[phase.id] = artifacts
                        products = tuple(result.evidence_products)
                        if products:
                            outcome.facts["evidence_products"] = _strict_facts(
                                {"products": list(products)}
                            )["products"]
                            pending_evidence.append((phase.id, products))
                        for message in messages:
                            logger.info("Phase %s: %s", phase.id, message)
                    except Exception as exc:
                        error = f"{type(exc).__name__}: {exc}"
                        if finalized:
                            warning = (
                                f"Phase {phase.id} sealed successfully but post-seal "
                                f"bookkeeping failed: {error}"
                            )
                            _warn(manifest, warning)
                            logger.warning(warning)
                        else:
                            outcome.status = (
                                "not-implemented"
                                if isinstance(exc, NotImplementedError)
                                else "error"
                            )
                            outcome.execution_status = "failed"
                            outcome.evidence_status = "invalid"
                            outcome.advance_allowed = False
                            outcome.error = error
                            outcome.gate_status = "blocked"
                            outcome.gate_reason = (
                                "Execution did not produce a valid seal: " + outcome.error
                            )
                            outcome.gate_provisional = False
                            outcome.outputs = []
                            outcome.output_artifacts = []
                            outcome.sealed_files = []
                            outcome.ingest_failures = [
                                item.as_dict() for item in phase.ingest_failures()
                            ]
                            outcome.facts = _strict_facts(outcome.facts)
                            manifest.error = manifest.error or outcome.error
                            manifest.stopped_at = manifest.stopped_at or phase.id
                            logger.exception(
                                "Phase %s failed; independent processing will continue", phase.id
                            )
                    finally:
                        ctx.active_phase_id = None
                    records = {item.phase_id: item for item in manifest.phases}
                    records[phase.id] = outcome
                    manifest.phases = [records[pid] for pid in selected_ids if pid in records]
                    ctx.phase_records[phase.id] = outcome.as_dict()
                    _write_manifest(layout, manifest)
                    if finalized and not outcome.advance_allowed:
                        consumer = selected[index + 1].id if index + 1 < len(selected) else None
                        if _can_feed_pending_gate_consumer(
                            source_phase_id=phase.id,
                            consumer_phase_id=consumer,
                            gate_status=outcome.gate_status,
                            qaqc_passed=outcome.qaqc_passed,
                            qaqc_pending=outcome.qaqc_pending,
                            execution_modes=modes,
                            rules=gate_rules,
                        ):
                            logger.warning(
                                "Phase %s gate remains blocked; continuing only to Phase %s "
                                "with provisional support evidence.",
                                phase.id,
                                consumer,
                            )
                        else:
                            manifest.stopped_at = manifest.stopped_at or phase.id
                            logger.warning(
                                "Phase %s gate does not permit advance; stopping (%s).",
                                phase.id,
                                outcome.gate_reason,
                            )
                            break
                return manifest
            except Exception as exc:
                original_failure = exc
                if resume and isinstance(exc, ResumeError):
                    raise
                manifest.error = f"{type(exc).__name__}: {exc}"
                raise
            finally:
                try:
                    if finalize_manifest:
                        manifest.finished_at = datetime.now(UTC).isoformat()
                        try:
                            _write_manifest(layout, manifest)
                        except Exception:
                            if original_failure is None:
                                raise
                            logger.exception("Failed to record the original startup error")
                            discard_unrecordable = not resume and not manifest.phases
                        else:
                            # Only now: a pipeline-run evidence record binds the source run's
                            # manifest bytes, which are final only once the run has closed.
                            for phase_id, products in pending_evidence:
                                _register_phase_evidence(
                                    config=config,
                                    run_id=run_id,
                                    phase_id=phase_id,
                                    products=products,
                                    logger=logger,
                                )
                finally:
                    _close_logger(logger)
                    if discard_unrecordable:
                        # Cleanup cannot replace the execution error that made the run unrecordable.
                        with suppress(OSError):
                            _discard_unrecordable_new_run(layout)


def _write_phase_qaqc(ctx: RunContext, phase: Phase, report) -> Path:
    name = f"{ctx.config.register_prefix}_Phase{phase.id}_QAQC_Log.xlsx"
    path = ctx.phase_dir(phase.id) / name
    report.write_xlsx(path)
    return path


def _write_manifest(layout: RunLayout, manifest: RunManifest) -> Path:
    path = layout.manifest_path
    temporary = layout.run_dir / ".run_manifest.json.tmp"
    temporary.write_text(
        json.dumps(manifest.as_dict(), indent=2, allow_nan=False) + "\n",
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
