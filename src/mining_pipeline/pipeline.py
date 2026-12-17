"""The runner: one registered scientific operation through the sealed run lifecycle.

A run binds the operation's exact inputs, configuration, code and execution policy, executes it
into a staging folder, judges its QA/QC and seals its outputs under ``phases/<phase id>``. It
writes a per-run log and a run manifest that records the outcome, including a failure.
"""

from __future__ import annotations

import json
import logging
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

from mining_pipeline import __version__
from mining_pipeline.config import InputRecord, ProjectConfig, load_config, load_register
from mining_pipeline.core.datasets.atomic import atomic_bytes
from mining_pipeline.core.datasets.code_identity import CODE_IDENTITY_ALGORITHM, scoped_code_digest
from mining_pipeline.core.datasets.environment_identity import execution_environment
from mining_pipeline.core.datasets.fingerprints import sha256_bytes, sha256_json
from mining_pipeline.core.datasets.paths import remove_tree
from mining_pipeline.core.datasets.run_artifacts import has_symlink_component
from mining_pipeline.core.datasets.run_records import RunStorageError, validate_run_id
from mining_pipeline.core.execution_policy import ExecutionPolicyBinding, resolve_execution_policy
from mining_pipeline.core.gates import evaluate_gate
from mining_pipeline.core.methodology import CONTRACT_FILES, methodology_resource_bytes
from mining_pipeline.core.qaqc import Decision, QAQCReport
from mining_pipeline.engine.input_snapshot import (
    InputCandidate,
    InputHashCache,
    InputSnapshot,
    InputSnapshotError,
    InputStatus,
    build_input_snapshot,
)
from mining_pipeline.engine.run_context import RunContext
from mining_pipeline.engine.storage.content_store import ContentStore
from mining_pipeline.engine.storage.run_inventory import runs_read_by_path
from mining_pipeline.engine.storage.run_manifest import (
    PhaseOutcome,
    RunManifest,
    load_run_manifest,
    record_consumer,
    run_consumers,
)
from mining_pipeline.engine.storage.run_storage import (
    INPUT_HASH_CACHE_NAME,
    ProjectExecutionLock,
    RunLayout,
    generate_run_id,
    prepare_staging_phase,
    seal_and_finalize_phase,
    validate_execution_roots,
)
from mining_pipeline.engine.workflows.operations import OperationPhase, resolve_operation
from mining_pipeline.products.workbooks import write_qaqc_log
from mining_pipeline.strict_json import json_facts


class ResumeError(RunStorageError):
    """Raised when an existing run cannot be resumed without changing its identity."""


def _warn(manifest: RunManifest, warning: str) -> None:
    if warning not in manifest.warnings:
        manifest.warnings.append(warning)


# --------------------------------------------------------------------------- #
# immutable execution identity and resume
# --------------------------------------------------------------------------- #


def _project_configuration_identity(config: ProjectConfig) -> str:
    data = config.model_dump(mode="json", context={"config_serialization_version": "v2"})
    data.pop("base_dir", None)
    return sha256_json(data)


def _methodology_contract_identity() -> str:
    """Hash the methodology files every run reads: the execution policy and the processing
    standard, which lies under every licence's configuration. An operation's other methodology
    files are bound as its inputs (``ScientificOperation.methodology``)."""

    records: list[dict[str, object]] = []
    for name in sorted(CONTRACT_FILES):
        payload = methodology_resource_bytes(name)
        records.append(
            {
                "resource": name,
                "sha256": sha256_bytes(payload),
                "size_bytes": len(payload),
            }
        )
    return sha256_json(records)


def _code_identity() -> str:
    digest = scoped_code_digest({"mining_pipeline.pipeline"})
    return f"{__version__}:{CODE_IDENTITY_ALGORITHM}:{digest}"


def _execution_identity(
    config: ProjectConfig,
    register: list[InputRecord],
    *,
    environment: dict[str, str],
    selected_phases: list[str],
    dry_run: bool,
    execution_policy: ExecutionPolicyBinding,
    input_snapshots: tuple[InputSnapshot, ...],
) -> dict[str, str]:
    parameters = {
        "selected_phases": selected_phases,
        "dry_run": dry_run,
        "execution_policy": execution_policy.model_dump(mode="json"),
    }
    register_data = [item.model_dump(mode="json") for item in register]
    return {
        "input_register_sha256": sha256_json(register_data),
        "project_configuration_sha256": _project_configuration_identity(config),
        "methodology_contract_sha256": _methodology_contract_identity(),
        "code_version": _code_identity(),
        "environment_sha256": sha256_json(environment),
        "parameters_sha256": sha256_json(parameters),
        "execution_policy_sha256": execution_policy.policy_sha256,
        "phase_inputs_sha256": sha256_json(
            {item.phase_id: item.snapshot_sha256 for item in input_snapshots}
        ),
    }


def _input_snapshot(operation: OperationPhase, cache: InputHashCache) -> InputSnapshot:
    try:
        candidates = operation.input_candidates()
    except Exception as exc:
        candidates = (
            InputCandidate(
                source_key=f"phase:{operation.id}",
                configured_path="configured phase inputs",
                status=InputStatus.FAILED,
                reason=f"{type(exc).__name__}: {exc}",
            ),
        )
    return build_input_snapshot(operation.id, candidates, cache=cache)


def _failed_snapshot_entries(snapshot: InputSnapshot) -> list[str]:
    return [
        f"Phase {snapshot.phase_id} {','.join(entry.source_keys)}: {entry.reason}"
        for entry in snapshot.entries
        if entry.status is InputStatus.FAILED
    ]


def _strict_facts(value: dict[str, object]) -> dict[str, object]:
    """Phase facts as strict JSON: a missing measurement is ``null``, never NaN."""

    facts = json_facts(dict(value))
    if not isinstance(facts, dict):
        return {}
    # The round trip turns enum and other str/int subclasses into the plain values a reader of
    # the written manifest sees, so the in-memory record equals the one on disk.
    return cast(dict[str, object], json.loads(json.dumps(facts, allow_nan=False)))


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
    remove_tree(stage)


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
    remove_tree(phase_dir)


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
    allowed_files = {layout.log_path}
    allowed_directories = {layout.logs_dir, layout.staging_root, layout.phases_root}
    for path in root.rglob("*"):
        if has_symlink_component(path) or (path.is_file() and path not in allowed_files):
            return
        if path.is_dir() and path not in allowed_directories:
            return
    remove_tree(root)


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


def _execute(
    operation: OperationPhase,
    ctx: RunContext,
    outcome: PhaseOutcome,
    *,
    layout: RunLayout,
    snapshot: InputSnapshot,
    cache: InputHashCache,
    manifest: RunManifest,
    logger: logging.Logger,
) -> None:
    """Run, judge and seal the operation, recording what happened in ``outcome``.

    Only a report with items and no failure is sealed, so a sealed operation's gate is always
    GO, provisional while items remain pending.
    """

    finalized = False
    try:
        failed = _failed_snapshot_entries(snapshot)
        if failed:
            raise InputSnapshotError(
                "configured inputs could not be inventoried: " + "; ".join(failed)
            )
        operation.check_declarations(snapshot)
        prepare_staging_phase(layout, operation.id)
        result = operation.run(ctx)
        if _input_snapshot(operation, cache) != snapshot:
            raise InputSnapshotError("configured inputs changed during execution")
        outcome.facts = _strict_facts(result.facts)
        # Completion stays local: the qualifications the results inherit are recorded beside
        # it, for every reader, and gate nothing unless the invocation asks for dispositions.
        outcome.facts["inherited_qualifications"] = operation.inherited
        messages = list(dict.fromkeys(result.messages))
        outcome.facts["messages"] = messages
        report = operation.qaqc(ctx)
        operation.judge_inheritance(report)
        qaqc_path = _write_phase_qaqc(ctx, operation.id, report)
        outcome.facts["qaqc"] = [item.as_row() for item in report.items]
        outcome.facts = _strict_facts(outcome.facts)
        outcome.qaqc_passed = report.passed
        outcome.qaqc_pending = report.has_pending
        outcome.pending_human_review_or_qaqc_count = sum(
            item.decision is Decision.PENDING for item in report.items
        )
        outcome.evidence_status = (
            "invalid" if report.has_failures else "data_gap" if report.has_pending else "complete"
        )
        decision = evaluate_gate(report)
        if not report.passed:
            raise RunStorageError("deterministic QA/QC failed: " + decision.reason)
        outcome.status = "ok"
        outcome.execution_status = "complete"
        outcome.gate_status = decision.status.value
        outcome.gate_reason = decision.reason
        outcome.gate_provisional = decision.provisional
        outcome.advance_allowed = decision.can_advance
        store = ContentStore.configured()
        sealed_outputs, artifacts, sealed = seal_and_finalize_phase(
            layout, operation.id, [*result.outputs, qaqc_path], store=store
        )
        # From here the phase is immutably sealed. A later failure is bookkeeping and must not
        # rewrite the outcome into one that contradicts the seal.
        finalized = True
        if store is not None:
            outcome.facts = _strict_facts({**outcome.facts, "content_store": store.record()})
        outcome.outputs, outcome.output_artifacts, outcome.sealed_files = (
            [path.relative_to(layout.run_dir).as_posix() for path in sealed_outputs],
            list(artifacts),
            list(sealed),
        )
        for message in messages:
            logger.info("Phase %s: %s", operation.id, message)
    except Exception as exc:
        error = f"{type(exc).__name__}: {exc}"
        if finalized:
            warning = (
                f"Phase {operation.id} sealed successfully but post-seal bookkeeping failed: "
                f"{error}"
            )
            _warn(manifest, warning)
            logger.warning(warning)
        else:
            outcome.status = "error"
            outcome.execution_status = "failed"
            outcome.evidence_status = "invalid"
            outcome.advance_allowed = False
            outcome.error = error
            outcome.gate_status = "blocked"
            outcome.gate_reason = "Execution did not produce a valid seal: " + error
            outcome.gate_provisional = False
            outcome.outputs = []
            outcome.output_artifacts = []
            outcome.sealed_files = []
            outcome.facts = _strict_facts(outcome.facts)
            manifest.error = manifest.error or error
            manifest.stopped_at = manifest.stopped_at or operation.id
            logger.exception("Operation %s (Phase %s) failed", operation.operation.id, operation.id)


def run_pipeline(
    config: ProjectConfig,
    register: list[InputRecord],
    *,
    workflow: str,
    spec: Path,
    dry_run: bool = False,
    run_id: str | None = None,
    resume: bool = False,
) -> RunManifest:
    """Execute one registered scientific operation through the sealed run lifecycle.

    A failure stays explicit in the run record. Resume verifies the existing seal and identity
    before reusing completed work, and is refused for a run that other runs bind.
    """
    if resume and run_id is None:
        raise ResumeError("resume requires an explicit run ID")
    operation = resolve_operation(workflow, spec)
    operation.bind_context(config, register)
    selected_ids = [operation.id]
    workflow_binding: dict[str, object] = dict(operation.binding)
    run_id = validate_run_id(run_id or generate_run_id())
    layout = RunLayout(config.runs_root, run_id)
    validate_execution_roots(config.raw_root, config.output_root, config.runs_root)
    policy = resolve_execution_policy(selected_ids, dry_run=dry_run)
    recorded: RunManifest | None = None
    if resume:
        try:
            recorded = load_run_manifest(layout, for_resume=True, verify=False)
        except RunStorageError as exc:
            raise ResumeError(str(exc)) from exc
    with (
        InputHashCache(config.runs_root / INPUT_HASH_CACHE_NAME) as hash_cache,
        ProjectExecutionLock(config.runs_root, run_id),
    ):
        if resume:
            consumers = [f"run {item}" for item in run_consumers(config.runs_root, run_id)]
            if consumers:
                raise ResumeError(
                    f"run {run_id} cannot be resumed: {', '.join(consumers)} bind its "
                    "recorded manifest bytes, which resuming would rewrite; start a new run "
                    "instead"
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
            workflow=workflow_binding,
        )
        finalize_manifest = not resume
        original_failure: Exception | None = None
        discard_unrecordable = False
        try:
            environment = execution_environment()
            manifest.execution_environment = environment
            snapshot = _input_snapshot(operation, hash_cache)
            manifest.input_snapshots = [snapshot]
            identity = _execution_identity(
                config,
                register,
                environment=environment,
                selected_phases=selected_ids,
                dry_run=dry_run,
                execution_policy=policy,
                input_snapshots=(snapshot,),
            )
            identity["workflow_sha256"] = sha256_json(workflow_binding)
            identity["workflow_code_sha256"] = scoped_code_digest(operation.code_modules)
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
                completed = next((item for item in recorded.phases if item.status == "ok"), None)
                if completed is not None or dry_run:
                    if completed is not None and manifest.error:
                        manifest.error = ""
                        manifest.stopped_at = ""
                        manifest.finished_at = datetime.now(UTC).isoformat()
                        _write_manifest(layout, manifest)
                        logger.info("Resume verified a completed run; no work repeated.")
                    return manifest
                _discard_partial_stage(layout, operation.id)
                _discard_unrecorded_finalized_phase(layout, operation.id)
                finalize_manifest = True
                manifest.error = ""
                manifest.stopped_at = ""
                manifest.finished_at = ""
            manifest.execution_identity = identity
            manifest.execution_environment = environment
            manifest.input_snapshots = [snapshot]
            _write_manifest(layout, manifest)
            if dry_run:
                manifest.warnings.extend(
                    f"Phase {snapshot.phase_id} {entry.status}: {entry.configured_path}: "
                    f"{entry.reason}"
                    for entry in snapshot.entries
                    if entry.status in {InputStatus.MISSING, InputStatus.FAILED}
                )
                return manifest
            record_consumer(
                layout, operation.sealed_run_inputs, runs_read_by_path(snapshot.entries)
            )
            operation.inherit(snapshot, layout)
            outcome = PhaseOutcome(
                operation.id,
                operation.name,
                operation.mode,
                policy.phase_modes[0].execution_mode,
                "pending",
            )
            _execute(
                operation,
                RunContext(config, register, run_id),
                outcome,
                layout=layout,
                snapshot=snapshot,
                cache=hash_cache,
                manifest=manifest,
                logger=logger,
            )
            manifest.phases = [outcome]
            _write_manifest(layout, manifest)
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
            finally:
                _close_logger(logger)
                if discard_unrecordable:
                    # Cleanup cannot replace the execution error that made the run unrecordable.
                    with suppress(OSError):
                        _discard_unrecordable_new_run(layout)


def _write_phase_qaqc(ctx: RunContext, phase_id: str, report: QAQCReport) -> Path:
    name = f"{ctx.config.register_prefix}_Phase{phase_id}_QAQC_Log.xlsx"
    return write_qaqc_log(ctx.phase_dir(phase_id) / name, report)


def _write_manifest(layout: RunLayout, manifest: RunManifest) -> Path:
    path = layout.manifest_path
    payload = json.dumps(manifest.as_dict(), indent=2, allow_nan=False) + "\n"
    atomic_bytes(path, payload.encode("utf-8"))
    return path


def load_project(config_path: Path | str) -> tuple[ProjectConfig, list[InputRecord]]:
    """Convenience loader returning ``(config, register)``."""
    config = load_config(config_path)
    register = load_register(config.register_path)
    return config, register
